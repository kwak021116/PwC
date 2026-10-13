import json

from backend.services import analysis


def test_worker_environment_enables_crewai_tracing_from_dotenv(tmp_path, monkeypatch):
    monkeypatch.setattr(analysis, "ROOT", tmp_path)
    monkeypatch.setenv("CREWAI_TRACING_ENABLED", "false")
    (tmp_path / ".env").write_text(
        "CREWAI_TRACING_ENABLED=true\nOTEL_SDK_DISABLED=true\n",
        encoding="utf-8",
    )

    storage = tmp_path / "crew-storage"
    env = analysis.worker_environment(storage)

    assert env["CREWAI_TRACING_ENABLED"] == "true"
    assert env["OTEL_SDK_DISABLED"] == "false"
    assert env["CREWAI_STORAGE_DIR"] == str(storage)
    user_data = json.loads((storage / ".crewai_user.json").read_text(encoding="utf-8"))
    assert user_data["trace_consent"] is True
    assert user_data["first_execution_done"] is True


def test_worker_environment_keeps_tracing_disabled_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(analysis, "ROOT", tmp_path)
    monkeypatch.delenv("CREWAI_TRACING_ENABLED", raising=False)
    (tmp_path / ".env").write_text(
        "CREWAI_TRACING_ENABLED=false\nOTEL_SDK_DISABLED=false\n",
        encoding="utf-8",
    )

    storage = tmp_path / "crew-storage"
    env = analysis.worker_environment(storage)

    assert env["CREWAI_TRACING_ENABLED"] == "false"
    assert env["OTEL_SDK_DISABLED"] == "true"
    user_data = json.loads((storage / ".crewai_user.json").read_text(encoding="utf-8"))
    assert user_data["trace_consent"] is False
