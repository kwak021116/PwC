"""Independent process so page reloads and ASGI reloads do not interrupt AI review."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "src"))


def atomic_write(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def main(directory):
    from backend.services.token_usage import capture_usage
    from changhoon_review import full_pipeline as pipeline

    original_update = pipeline._update
    job_id = directory.parent.name
    pipeline._JOBS[job_id] = {}

    def update(job_id, **values):
        original_update(job_id, **values)
        atomic_write(directory / "progress.json", pipeline.get_full_run(job_id))

    pipeline._update = update
    with capture_usage(directory):
        pipeline._run_full_pipeline(
            job_id,
            pipeline.FullRunRequest(source="run"),
            data_dir=directory / "inputs",
            output_dir=directory / "result",
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
