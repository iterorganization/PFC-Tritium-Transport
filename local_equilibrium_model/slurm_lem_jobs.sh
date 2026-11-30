#!/bin/bash
# Run the LEM on a PFC-TT input folder with SLURM, like run_on_cluster/slurm_folder_jobs.sh does for FESTIM.
# Results go into the input folder:
#
#   <input folder>/lem_<name>/
#       results_<name>/sim_*.json             per-bin results (same names and format as FESTIM's results_<name>/)
#       profiles_<name>/sim_*_profiles.json   profiles (same format as FESTIM's profiles_<name>/)
#       logs/sim_<id>_<job>.out / .err        one log per sim (and lem_task_*/lem_merge_* for the SLURM jobs)
#       runtime_per_bin.csv, runtime_summary.json   runtimes (after merge)
#       case.json, meta/                      what the LEM read and its settings, per-bin run info
#
# Usage (from the PFC-TT home folder, as for FESTIM):
#   ~/local_equilibrium_model/slurm_lem_jobs.sh simulations/SOLPS012_boron_DT_mix            # all sims
#   ~/local_equilibrium_model/slurm_lem_jobs.sh simulations/SOLPS012_boron_DT_mix "0-4, 10"  # some Sim. IDs
#   ~/local_equilibrium_model/slurm_lem_jobs.sh SOLPS012_boron_DT_mix                        # bare name: searched in
#                                                                         # ./simulations, ./ and ../
# Keep a copy of this file per study if you like; the settings below are the only thing to edit.

# ======================= settings =======================
LEM_DIR="$(cd "$(dirname "$0")" && pwd)"                    # the folder this script is in
CONDA_ENV=PFC-TT                                            # environment with numpy, scipy, pandas
PYTHON="$HOME/.conda/envs/$CONDA_ENV/bin/python"            # its Python, by full path (as PFC-TT's own script:
                                                            # after 'conda activate', 'python' can still be Miniconda's)
# output points (when results are written; the solver chooses its own time steps):
N_RAMP=200           # pulses: points in each ramp side (before / after the flat top)
N_SS=300             # pulses: points in the flat top
N_WAIT=50            # waits: log-spaced points (dense at the start, where the release is fastest)
N_BAKE=10            # bakes: points in each bake phase (ramp-up, flat top, ramp-down)
N_PROF=3             # profiles per phase (0 = none)
WAIT=kinetic         # waits: kinetic (McNabb-Foster) or le (local equilibrium)
ISOTOPE_EXCHANGE=kinetic   # kinetic or instant
EXTRA=""             # any other 'lem_pfctt.py prepare' options, e.g. "--dt-max-pulse 0.5 --override D0=4e-7"
CHUNK=10             # sims per SLURM job (one sim takes seconds to a minute)
FORCE=0              # 1: rerun sims that are finished already (needed after changing settings). 0: run only
                     # the missing ones (e.g. after a failed job)
MERGE=1              # 1: after all jobs, collect the runtimes (runtime_per_bin.csv, runtime_summary.json)
PARTITION=all
TIME=02:00:00        # per job
MEM=2gb
# ========================================================

set -euo pipefail
if [ $# -lt 1 ]; then sed -n '2,20p' "$0"; exit 1; fi
INPUT_DIR="$1"
SIMS="${*:2}"

# ---------- resolve the input folder (as slurm_folder_jobs.sh) ----------
case "$INPUT_DIR" in
    /*|*/*) [ -d "$INPUT_DIR" ] || { echo "Error: input folder '$INPUT_DIR' not found"; exit 1; } ;;
    *)
        found=()
        for d in "./simulations/$INPUT_DIR" "./$INPUT_DIR" "../$INPUT_DIR"; do
            [ -d "$d" ] && found+=("$(cd "$d" && pwd)")
        done
        mapfile -t found < <(printf '%s\n' "${found[@]}" | awk 'NF && !seen[$0]++')
        if [ ${#found[@]} -eq 0 ]; then echo "Error: input folder '$INPUT_DIR' not found in ./simulations, ./ or ../"; exit 1; fi
        if [ ${#found[@]} -gt 1 ]; then echo "Error: '$INPUT_DIR' found in several places: ${found[*]}"; exit 1; fi
        INPUT_DIR="${found[0]}" ;;
esac
INPUT_DIR="$(cd "$INPUT_DIR" && pwd)"
NAME="$(basename "$INPUT_DIR")"
OUT="$INPUT_DIR/lem_$NAME"          # output folder; e.g. "$INPUT_DIR/lem_le_$NAME" for a second run

# ---------- environment (as for FESTIM) ----------
setup_env() {
    module load Miniconda3/23.10.0-1 2>/dev/null || true
    source /work/imas/opt/EasyBuild/software/Miniconda3/23.10.0-1/etc/profile.d/conda.sh
    conda activate "$CONDA_ENV"
    unset PYTHONPATH
    export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
}
setup_env
[ -x "$PYTHON" ] || { echo "Error: no Python at $PYTHON (set PYTHON at the top of $0)"; exit 1; }
"$PYTHON" -c "import numpy, scipy, pandas" || { echo "Error: $PYTHON lacks numpy/scipy/pandas"; exit 1; }

# ---------- read the input folder -> lem_<name>/case.json ----------
PREP=(--input-folder "$INPUT_DIR" --pfctt-layout --out "$OUT" --n-ramp "$N_RAMP" --n-ss "$N_SS" --n-wait "$N_WAIT"
      --n-bake "$N_BAKE" --n-prof "$N_PROF" --wait "$WAIT" --isotope-exchange "$ISOTOPE_EXCHANGE")
[ "$N_PROF" = 0 ] && PREP+=(--no-profiles)
[ -n "$SIMS" ] && PREP+=(--sims "$SIMS")
[ "$FORCE" = 1 ] && PREP+=(--force)
# shellcheck disable=SC2086
"$PYTHON" "$LEM_DIR/lem_pfctt.py" prepare "${PREP[@]}" $EXTRA
CASE="$OUT/case.json"
NB=$("$PYTHON" -c "import json,sys; print(len(json.load(open(sys.argv[1]))['bins']))" "$CASE")
NT=$(( (NB + CHUNK - 1) / CHUNK ))
mkdir -p "$OUT/logs"

# ---------- submit: NT jobs of CHUNK sims, then the merge (runtimes) ----------
ENV_LINES="module load Miniconda3/23.10.0-1 2>/dev/null || true
source /work/imas/opt/EasyBuild/software/Miniconda3/23.10.0-1/etc/profile.d/conda.sh
conda activate $CONDA_ENV
unset PYTHONPATH
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1"

JID=$(sbatch --parsable <<EOF
#!/bin/bash
#SBATCH --job-name=lem_$NAME
#SBATCH --array=0-$((NT - 1))
#SBATCH --output=$OUT/logs/lem_task_%A_%a.out
#SBATCH --error=$OUT/logs/lem_task_%A_%a.err
#SBATCH --time=$TIME
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=$MEM
#SBATCH --partition=$PARTITION
$ENV_LINES
"$PYTHON" -s "$LEM_DIR/lem_pfctt.py" run --case "$CASE" --chunk $CHUNK
EOF
)
MID=none
if [ "$MERGE" = 1 ]; then
MID=$(sbatch --parsable --dependency=afterany:"${JID%%;*}" <<EOF
#!/bin/bash
#SBATCH --job-name=lem_${NAME}_merge
#SBATCH --output=$OUT/logs/lem_merge_%j.out
#SBATCH --error=$OUT/logs/lem_merge_%j.err
#SBATCH --time=00:30:00
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=4gb
#SBATCH --partition=$PARTITION
$ENV_LINES
"$PYTHON" -s "$LEM_DIR/lem_pfctt.py" merge --case "$CASE"
EOF
)
fi
echo ""
echo "=========================================="
echo "LEM jobs submitted for $NAME"
echo "  input folder: $INPUT_DIR"
echo "  output:       $OUT"
echo "  sims: $NB in $NT job(s) of up to $CHUNK (array job ${JID%%;*}), merge job $MID"
echo ""
echo "Monitor: squeue -u \$USER     Logs: $OUT/logs/"
