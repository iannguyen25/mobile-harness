"""Run every repro case against one harness source tree, each with a hard timeout.

Usage: python run_all.py <harness-project-dir> <label> [timeout_seconds]
"""

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from repro import CASES  # noqa: E402

project = Path(sys.argv[1]).resolve()
label = sys.argv[2]
timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 15
python = project / ".venv" / "bin" / "python"
env = dict(os.environ, PYTHONPATH=str(project / "src"))
results = {}
for case in CASES:
    try:
        done = subprocess.run(
            [str(python), str(HERE / "repro.py"), case],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            cwd=str(project),
        )
        line = (done.stdout.strip().splitlines() or [""])[-1]
        try:
            results[case] = json.loads(line)
        except json.JSONDecodeError:
            results[case] = {"error": (done.stderr.strip().splitlines() or ["?"])[-1][:300]}
    except subprocess.TimeoutExpired:
        results[case] = {"TIMEOUT": f"no result after {timeout}s (process killed)"}
    print(f"[{label}] {case}: {json.dumps(results[case])[:400]}", flush=True)
(HERE / f"results_{label}.json").write_text(json.dumps(results, indent=2))
