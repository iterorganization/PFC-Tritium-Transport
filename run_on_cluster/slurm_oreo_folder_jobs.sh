#!/bin/bash
# Run OREO on a PFC-TT input folder with SLURM: the OREO counterpart of slurm_folder_jobs.sh (FESTIM).
# Fully kinetic by default: McNabb-Foster in pulses, waits and bakes (OREO's own default is local equilibrium in
# pulses and bakes).
#
# Usage (like slurm_folder_jobs.sh; from any folder, the script finds the PFC-TT home folder itself):
#   run_on_cluster/slurm_oreo_folder_jobs.sh DT1_holznerGDCbake               # all sims
#   run_on_cluster/slurm_oreo_folder_jobs.sh DT1_holznerGDCbake "0-4, 10"     # some Sim. IDs
#   CHUNK=2 PARTITION=all_debug TIME=00:30:00 run_on_cluster/slurm_oreo_folder_jobs.sh DT1_holzner "28"
# Every setting below can be given like that, as an environment variable.
#
# Input folder: the same as for FESTIM (input_table.csv, materials.csv, the scenario .py file that defines a
# top-level `scenario = ...`). The flux files are the ones the scenario's PlasmaDataHandling reads, found as FESTIM
# finds them: relative paths (data_folder = "data") from the PFC-TT home folder. Bake+GDC pulses: the GDC flux on
# top of the bake temperature, as in PFC-TT. Not supported by OREO: RISP pulses, temperature_models.py.
#
# Output (same names and format as FESTIM's results_<name>/ and profiles_<name>/):
#   <input folder>/oreo_<name>/
#       results_<name>/sim_*.json             per-sim results
#       profiles_<name>/sim_*_profiles.json   depth profiles
#       logs/                                 one log per sim, the SLURM logs
#       case.json, meta/                      inputs and settings OREO used, per-sim run info
#       runtime_per_bin.csv, runtime_summary.json   after the merge job
#
# Needs OREO (https://github.com/iterorganization/OREO, private) with Bake+GDC and scenario-path support, cloned
# next to PFC-TT by default (OREO_DIR), and a Python with numpy, scipy and pandas (the PFC-TT env has them).

# ======================= settings (environment variables override them) =======================
PFCTT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"            # PFC-TT home folder
OREO_DIR="${OREO_DIR:-$PFCTT_DIR/../OREO}"
PYTHON="${PYTHON:-$HOME/miniconda3/envs/PFC-TT/bin/python}"
# solvers: kinetic (McNabb-Foster) or le (local equilibrium)
PULSE="${PULSE:-kinetic}"; WAIT="${WAIT:-kinetic}"; BAKE="${BAKE:-kinetic}"
ISOTOPE_EXCHANGE="${ISOTOPE_EXCHANGE:-kinetic}"                         # kinetic or instant
# largest sub-steps (s): with plasma (pulses, the GDC of Bake+GDC) and in kinetic waits / bakes. OREO's defaults
# (1 s / 10 s) take hours per sim; 100 s / 3600 s were checked against 30 s / 1000 s on DT1_holzner (end-of-run
# inventories within 3e-4) and agree with FESTIM within 0.6 % on the whole wall
DT_MAX_PULSE="${DT_MAX_PULSE:-100}"; DT_MAX_KINETIC="${DT_MAX_KINETIC:-3600}"
# output points (when results are written; the solver chooses its own sub-steps)
N_RAMP="${N_RAMP:-50}"     # pulses: points in each ramp side (before / after the flat top)
N_SS="${N_SS:-10}"         # pulses: points in the flat top
N_WAIT="${N_WAIT:-50}"     # waits: log-spaced points
N_BAKE="${N_BAKE:-10}"     # bakes: points in each bake phase (ramp-up, flat top, ramp-down), + the GDC corners
N_PROF="${N_PROF:-3}"      # profiles per phase (0 = none)
SET="${SET:-}"             # more Settings / RunSettings values for 'prepare --set', e.g. "h0=0.01e-9 newton_rtol=1e-9"
EXTRA="${EXTRA:-}"         # more 'oreo_pfctt.py prepare' options, e.g. "--override D0=4e-7" (not --set: use SET)
OUT="${OUT:-}"             # output folder (default: <input folder>/oreo_<name>)
CHUNK="${CHUNK:-5}"        # sims per SLURM job, run one after the other (a fully kinetic sim takes ~5-10 min)
FORCE="${FORCE:-0}"        # 1: rerun sims that are finished already (needed after changing settings)
MERGE="${MERGE:-1}"        # 1: after all jobs, collect the runtimes
PARTITION="${PARTITION:-all}"
TIME="${TIME:-04:00:00}"   # per job
MEM="${MEM:-2gb}"
DRY_RUN="${DRY_RUN:-0}"    # 1: prepare and write the job scripts, but do not submit them (prints the sbatch lines)
# ==============================================================================================

set -e
if [ $# -eq 0 ]; then
    sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
fi
INPUT_DIR="$1"
SIMS="${*:2}"

# ---------- resolve the input folder (as slurm_folder_jobs.sh; bare names from the PFC-TT home folder) ----------
case "$INPUT_DIR" in
    /*|*/*)
        [ -d "$INPUT_DIR" ] || { echo "Error: input folder '$INPUT_DIR' not found"; exit 1; }
        INPUT_DIR="$(cd "$INPUT_DIR" && pwd)" ;;
    *)
        found=()
        for d in "$PFCTT_DIR/simulations/$INPUT_DIR" "$PFCTT_DIR/$INPUT_DIR" "$PFCTT_DIR/../$INPUT_DIR"; do
            [ -d "$d" ] && found+=("$(cd "$d" && pwd)")
        done
        mapfile -t found < <(printf '%s\n' "${found[@]}" | awk 'NF && !seen[$0]++')
        if [ ${#found[@]} -eq 0 ]; then
            echo "Error: input folder '$INPUT_DIR' not found in $PFCTT_DIR/simulations, $PFCTT_DIR or its parent"
            exit 1
        elif [ ${#found[@]} -gt 1 ]; then
            echo "Error: input folder '$INPUT_DIR' found in several places:"; printf '  %s\n' "${found[@]}"
            echo "  Give a path to choose one."
            exit 1
        fi
        INPUT_DIR="${found[0]}" ;;
esac
NAME="$(basename "$INPUT_DIR")"
OUT="${OUT:-$INPUT_DIR/oreo_$NAME}"
for f in input_table.csv materials.csv; do
    [ -f "$INPUT_DIR/$f" ] || { echo "Error: $INPUT_DIR/$f not found"; exit 1; }
done

# ---------- the scenario file: the .py file defining a top-level `scenario = ...` (as slurm_folder_jobs.sh) ----------
SCENARIOS=()
while IFS= read -r py; do
    if grep -q -E '^scenario[[:space:]]*(:[^=]*)?=[^=]' "$py"; then SCENARIOS+=("$py"); fi
done < <(find "$INPUT_DIR" -maxdepth 1 -type f -name "*.py" ! -name "mesh.py" ! -name "temperature_models.py" | sort)
if [ ${#SCENARIOS[@]} -ne 1 ]; then
    echo "Error: ${#SCENARIOS[@]} .py files in '$INPUT_DIR' define a top-level 'scenario = ...' (need exactly one)"
    printf '  %s\n' "${SCENARIOS[@]}"
    exit 1
fi
SCENARIO_FILE="${SCENARIOS[0]}"

# ---------- environment ----------
unset PYTHONPATH
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
[ -x "$PYTHON" ] || { echo "Error: no Python at $PYTHON (set PYTHON)"; exit 1; }
[ -f "$OREO_DIR/oreo_pfctt.py" ] || { echo "Error: no OREO at $OREO_DIR (set OREO_DIR)"; exit 1; }
OREO_DIR="$(cd "$OREO_DIR" && pwd)"
"$PYTHON" -s -c "import numpy, scipy, pandas" || { echo "Error: $PYTHON lacks numpy, scipy or pandas"; exit 1; }

echo "OREO on $NAME"
echo "  input folder: $INPUT_DIR"
echo "  scenario:     $SCENARIO_FILE"
echo "  OREO:         $OREO_DIR ($(git -C "$OREO_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?'))"
echo "  solvers:      pulse=$PULSE wait=$WAIT bake=$BAKE, dt_max pulse/kinetic = $DT_MAX_PULSE/$DT_MAX_KINETIC s"

# ---------- read the input folder -> case.json (from the PFC-TT home folder, as FESTIM reads the flux files) ----------
PREP=(--input-folder "$INPUT_DIR" --scenario "$SCENARIO_FILE" --data-root "$PFCTT_DIR" --pfctt-layout --out "$OUT"
      --n-ramp "$N_RAMP" --n-ss "$N_SS" --n-wait "$N_WAIT" --n-bake "$N_BAKE" --n-prof "$N_PROF"
      --wait "$WAIT" --isotope-exchange "$ISOTOPE_EXCHANGE" --dt-max-pulse "$DT_MAX_PULSE"
      --set pulse="$PULSE" bake="$BAKE" dt_max_kinetic="$DT_MAX_KINETIC" $SET)
[ "$N_PROF" = 0 ] && PREP+=(--no-profiles)
[ -n "$SIMS" ] && PREP+=(--sims "$SIMS")
[ "$FORCE" = 1 ] && PREP+=(--force)
cd "$PFCTT_DIR"
# shellcheck disable=SC2086
"$PYTHON" -s "$OREO_DIR/oreo_pfctt.py" prepare "${PREP[@]}" $EXTRA
CASE="$OUT/case.json"
"$PYTHON" -s -c "
import json, sys
c = json.load(open(sys.argv[1]))
for pt, f in sorted(c['inputs']['flux'].items()):
    print(f'  flux {pt:5s} {f}')
n = sum(1 for e in c['events'] if e.get('gdc'))
if n:
    print(f'  {n} Bake+GDC bake(s): GDC flux from the GDC file on top of the bake temperature')" "$CASE"
NB=$("$PYTHON" -s -c "import json,sys; print(len(json.load(open(sys.argv[1]))['bins']))" "$CASE")
NT=$(( (NB + CHUNK - 1) / CHUNK ))
mkdir -p "$OUT/logs"

# ---------- job scripts: NT jobs of CHUNK sims, then the merge (runtimes) ----------
ENV_LINES="unset PYTHONPATH
export PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1"
RUN_JOB="$OUT/logs/oreo_run_job.sh"
cat > "$RUN_JOB" <<EOF
#!/bin/bash
#SBATCH --job-name=oreo_$NAME
#SBATCH --array=0-$((NT - 1))
#SBATCH --output=$OUT/logs/oreo_task_%A_%a.out
#SBATCH --error=$OUT/logs/oreo_task_%A_%a.err
#SBATCH --time=$TIME
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=$MEM
#SBATCH --partition=$PARTITION
#SBATCH --chdir=$PFCTT_DIR
$ENV_LINES
"$PYTHON" -s "$OREO_DIR/oreo_pfctt.py" run --case "$CASE" --chunk $CHUNK
EOF
MERGE_JOB="$OUT/logs/oreo_merge_job.sh"
cat > "$MERGE_JOB" <<EOF
#!/bin/bash
#SBATCH --job-name=oreo_${NAME}_merge
#SBATCH --output=$OUT/logs/oreo_merge_%j.out
#SBATCH --error=$OUT/logs/oreo_merge_%j.err
#SBATCH --time=00:30:00
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=4gb
#SBATCH --partition=$PARTITION
#SBATCH --chdir=$PFCTT_DIR
$ENV_LINES
"$PYTHON" -s "$OREO_DIR/oreo_pfctt.py" merge --case "$CASE"
EOF

if [ "$DRY_RUN" = 1 ]; then
    echo ""
    echo "DRY_RUN=1: nothing submitted. $NB sim(s) in $NT job(s) of up to $CHUNK. To submit:"
    echo "  sbatch $RUN_JOB"
    [ "$MERGE" = 1 ] && echo "  sbatch --dependency=afterany:<job id> $MERGE_JOB"
    exit 0
fi
JID=$(sbatch --parsable "$RUN_JOB")
MID=none
[ "$MERGE" = 1 ] && MID=$(sbatch --parsable --dependency=afterany:"${JID%%;*}" "$MERGE_JOB")
echo ""
echo "=========================================="
echo "OREO jobs submitted for $NAME"
echo "  output: $OUT"
echo "  sims: $NB in $NT job(s) of up to $CHUNK (array job ${JID%%;*}), merge job $MID"
echo ""
echo "Monitor: squeue -u \$USER     Logs: $OUT/logs/"
echo "  sims finished:   ls $OUT/meta | wc -l    (of $NB)"
echo "  running sims:    tail -n 1 $OUT/logs/sim_*_${JID%%;*}_*.out    (a line every ~5 % of the events)"
