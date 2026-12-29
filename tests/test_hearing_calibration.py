"""Kalibrierung trennt Berechnung, Gates und produktive Uebernahme."""
import json
import csv
from pathlib import Path

import pytest

from tests.test_hearing_sources import source_fixture
from tests.test_audit_candidate_set import candidate_set
from tests.test_hearing_ram_calibration import ram_set


def _csv_single(tmp_path, *, rated=False):
    # Nur CSV-Vertrag: keine Audiodatei, kein Cache und keine Qualitaetsbehauptung.
    import csv
    from tools import rate_transitions as rate
    root = tmp_path / "csv-single"
    root.mkdir()
    for name, fields, rows in (
        ("merkmale.csv", ("pair_id", *rate.ALLE_FAKTOREN), [
            {"pair_id": str(i), **{f: (i + 1) / 4 for f in rate.ALLE_FAKTOREN}}
            for i in range(2)]),
        ("bewertung.csv", ("pair_id", "clip", "bewertung"), [
            {"pair_id": str(i), "clip": f"clips/{i}.wav", "bewertung": str(2 + 2 * i) if rated else ""}
            for i in range(2)]),
    ):
        with (root / name).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    return root


def _normalize_single_proposal_for_golden(proposal, snapshot_root):
    from hpg_core.hearing_calibration import _digest

    normalized = json.loads(json.dumps(proposal, allow_nan=False))
    normalized["binding"]["set_path"] = "$SET_ROOT"
    normalized["binding"]["build"]["sha256"] = "$ALGORITHM_BUILD_SHA256"
    normalized["binding"]["build"]["files"] = "$ALGORITHM_BUILD_FILES"
    normalized["output"] = normalized["output"].replace(str(snapshot_root), "$SNAPSHOT_ROOT")
    normalized["proposal_sha256"] = _digest(
        {key: value for key, value in normalized.items() if key != "proposal_sha256"}
    )
    return normalized


def test_csv_single_existing_clips_are_never_traversed_read_hashed_or_copied(tmp_path, monkeypatch):
    from hpg_core import hearing_sources
    from hpg_core.hearing_calibration import compute_proposal, validate_proposal
    root = _csv_single(tmp_path, rated=True)
    clips = root / "clips"
    nested = clips / "nested"
    nested.mkdir(parents=True)
    audio = nested / "valuable.wav"
    audio.write_bytes(b"synthetic existing audio must remain untouched")
    (root / "gewichte.json").write_bytes(b"old output")
    real_rglob, real_iterdir = Path.rglob, Path.iterdir
    real_read, real_open = Path.read_bytes, Path.open
    real_fingerprint = hearing_sources._fingerprint
    def guard(path):
        if path == clips or clips in path.parents:
            pytest.fail("Legacy CSV-Fit darf den Clips-Unterbaum nicht betreten")
    def rglob(path, *args, **kwargs):
        # Rekursive Enumeration der Satzwurzel betritt ebenfalls clips/**.
        if path == root:
            pytest.fail("Legacy CSV-Fit darf die Satzwurzel nicht rekursiv durchlaufen")
        guard(path)
        return real_rglob(path, *args, **kwargs)
    def iterdir(path):
        guard(path)
        return real_iterdir(path)
    def read(path):
        guard(path)
        return real_read(path)
    def open_file(path, *args, **kwargs):
        guard(path)
        return real_open(path, *args, **kwargs)
    def fingerprint(path, *args, **kwargs):
        guard(Path(path))
        return real_fingerprint(path, *args, **kwargs)
    monkeypatch.setattr(Path, "rglob", rglob)
    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr(hearing_sources, "_fingerprint", fingerprint)
    op = tmp_path / "operation"
    op.mkdir()
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(op / "child_preferences.json"))
    proposal = compute_proposal(root, None, operation_root=op, operation_id="1" * 32, seed=1)
    validate_proposal(proposal)
    assert proposal["fit_status"] == "passed"
    assert set(proposal["binding"]["files"]) == {"merkmale.csv", "bewertung.csv", "gewichte.json"}
    assert not list(op.rglob("*.wav"))
    with real_open(audio, "rb") as handle:
        assert handle.read() == b"synthetic existing audio must remain untouched"


@pytest.mark.parametrize("name", ["private.json", "extra.wav", "nested"])
def test_csv_single_rejects_unknown_root_metadata_without_traversal(tmp_path, name):
    from hpg_core.hearing_calibration import snapshot
    root = _csv_single(tmp_path)
    extra = root / name
    if name == "nested":
        extra.mkdir()
    else:
        extra.write_bytes(b"unknown root data")
    with pytest.raises(ValueError):
        snapshot(root, None, seed=1, genres=())


def test_csv_single_rejects_metadata_link(tmp_path):
    from hpg_core.hearing_calibration import snapshot
    root = _csv_single(tmp_path)
    metadata = root / "merkmale.csv"
    outside = tmp_path / "outside.csv"
    metadata.replace(outside)
    try:
        metadata.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Metadaten-Link auf diesem Host nicht verfuegbar: {exc}")
    with pytest.raises(ValueError):
        snapshot(root, None, seed=1, genres=())


def test_csv_single_rejects_duplicate_rating_pair_before_fit(tmp_path):
    from hpg_core.hearing_calibration import snapshot
    root = _csv_single(tmp_path, rated=True)
    ratings = root / "bewertung.csv"
    lines = ratings.read_text(encoding="utf-8").splitlines()
    ratings.write_text("\n".join((*lines, lines[1], "")), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate|doppelt|eindeutig|1:1"):
        snapshot(root, None, seed=1, genres=())


@pytest.mark.parametrize("defect", [
    "duplicate_metric", "rating_id_mismatch", "invalid_note", "nonfinite_factor",
    "unknown_metric_column", "unsafe_clip_reference",
])
def test_csv_single_validator_rejects_malformed_metadata(tmp_path, defect):
    from hpg_core.hearing_calibration import validate_set
    root = _csv_single(tmp_path, rated=True)
    path = root / ("merkmale.csv" if defect in {"duplicate_metric", "nonfinite_factor", "unknown_metric_column"} else "bewertung.csv")
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = list(reader.fieldnames or ())
        rows = list(reader)
    if defect == "duplicate_metric":
        rows.append(dict(rows[0]))
    elif defect == "rating_id_mismatch":
        rows[0]["pair_id"] = "unbekannt"
        rows[0]["clip"] = "clips/unbekannt.wav"
    elif defect == "invalid_note":
        rows[0]["bewertung"] = "4.5"
    elif defect == "nonfinite_factor":
        from tools import rate_transitions as rate
        rows[0][rate.ALLE_FAKTOREN[0]] = "nan"
    elif defect == "unknown_metric_column":
        columns.append("unbekannt")
        for row in rows:
            row["unbekannt"] = "x"
    else:
        rows[0]["clip"] = "clips/../outside.wav"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError):
        validate_set(root)


@pytest.mark.parametrize("old_output", [False, True])
@pytest.mark.artifact_contract
def test_csv_single_real_fit_without_cache_audio_preserves_old_output(tmp_path, monkeypatch, old_output, qtbot):
    import json
    from PyQt6.QtWidgets import QPushButton
    from hpg_core import hearing_panel
    from hpg_core.hearing_calibration import compute_proposal, validate_proposal
    root = _csv_single(tmp_path, rated=True)
    if old_output:
        (root / "gewichte.json").write_bytes(b"old output stays untouched")
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    op = tmp_path / "operation"
    op.mkdir()
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(op / "child_preferences.json"))
    proposal = compute_proposal(root, None, operation_root=op, operation_id="1" * 32, seed=1)
    validate_proposal(proposal)
    assert proposal["fit_status"] == "passed"
    assert proposal["single_proposal"]
    from PyQt6.QtWidgets import QPlainTextEdit
    from hpg_core.hearing_panel import HearingCalibrationResultDialog
    dialog = HearingCalibrationResultDialog(proposal)
    qtbot.addWidget(dialog)
    summary = dialog.findChild(QPlainTextEdit).toPlainText()
    assert "Gewichtsentwurf – NICHT aktiv übernommen" in summary
    assert "95-%-Bootstrapintervalle" in summary
    assert "Aktive App-Gewichte blieben unverändert" in summary
    assert proposal["binding"]["cache_path"] is None
    assert proposal["binding"]["cache"] is None
    assert proposal["binding"]["sources"] == {}
    assert not proposal["audit_passed"] and not proposal["gate_updates"]
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before
    assert not list(op.rglob("*.wav"))
    target = tmp_path / f"dialog-report-{old_output}.json"
    monkeypatch.setattr(
        hearing_panel.QFileDialog, "getSaveFileName",
        lambda *_args: (str(target), "JSON (*.json)"),
    )
    save_button = next(
        button for button in dialog.findChildren(QPushButton)
        if button.text() == "Bericht / Vorschlag speichern"
    )
    save_button.click()
    exported = json.loads(target.read_text(encoding="utf-8"))
    validate_proposal(exported)
    assert exported == proposal
    assert dialog.status_label.text() == f"Bericht gespeichert: {target}"


@pytest.mark.artifact_contract
def test_single_fit_cli_output_matches_native_report_and_roundtrips(tmp_path, monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from hpg_core.hearing_calibration import compute_proposal, export_proposal, validate_proposal
    from tools import rate_transitions as rate

    root = _csv_single(tmp_path, rated=True)
    operation_root = tmp_path / "single-fit-operation"
    operation_root.mkdir()
    monkeypatch.setenv(
        "HPG_CANDIDATE_PREFERENCES_FILE",
        str(operation_root / "child_preferences.json"),
    )
    native = compute_proposal(
        root, None, operation_root=operation_root, operation_id="7" * 32, seed=1,
    )
    validate_proposal(native)
    proposal_golden = json.loads(
        (Path(__file__).parent / "fixtures" / "single_fit_proposal_content.json").read_text(
            encoding="utf-8"
        )
    )
    normalized_proposal = _normalize_single_proposal_for_golden(
        native, operation_root / "snapshot"
    )
    canonical_proposal = json.dumps(
        normalized_proposal, sort_keys=True, ensure_ascii=False, allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    assert hashlib.sha256(canonical_proposal).hexdigest() == proposal_golden["sha256"]

    assert rate.befehl_fit(SimpleNamespace(dir=root, seed=1, genre=None)) == 0
    cli_report = json.loads((root / "gewichte.json").read_bytes())
    assert cli_report == native["single_proposal"]
    golden = json.loads(
        (Path(__file__).parent / "fixtures" / "single_fit_report_content.json").read_text(
            encoding="utf-8"
        )
    )
    canonical = json.dumps(
        cli_report, sort_keys=True, ensure_ascii=False, allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    assert hashlib.sha256(canonical).hexdigest() == golden["sha256"]

    export_path = export_proposal(native, tmp_path / "single-fit-proposal.json")
    exported = json.loads(export_path.read_bytes())
    validate_proposal(exported)
    assert exported == native
    assert not (operation_root / "child_preferences.json").exists()


def test_single_fit_cli_does_not_replace_existing_output(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from tools import rate_transitions as rate

    root = _csv_single(tmp_path, rated=True)
    output = root / "gewichte.json"
    output.write_bytes(b"valuable existing output")
    with pytest.raises(FileExistsError):
        rate.befehl_fit(SimpleNamespace(dir=root, seed=1, genre=None))
    assert output.read_bytes() == b"valuable existing output"
    assert not list(root.glob(".gewichte.json.*.tmp"))


def test_strict_new_json_writer_rejects_nonfinite_without_publishing(tmp_path):
    from tools.rate_transitions import _schreibe_json_neu_atomar

    target = tmp_path / "gewichte.json"
    with pytest.raises(ValueError):
        _schreibe_json_neu_atomar(target, {"weight": float("nan")})
    assert not target.exists()
    assert not list(tmp_path.glob(".gewichte.json.*.tmp"))


@pytest.mark.gui
@pytest.mark.integration
def test_single_fit_from_app_button_shows_real_draft_without_applying(
    tmp_path, monkeypatch, qtbot
):
    from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QPlainTextEdit
    from hpg_core import candidate_preferences, hearing_panel
    from tests.hearing_e2e_fixtures import managed_hearing_jobs
    from tests.test_main_window import _window
    import main

    root = _csv_single(tmp_path, rated=True)
    before_files = {path.name: path.read_bytes() for path in root.iterdir() if path.is_file()}
    preference_path = tmp_path / "active-preferences.json"
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(preference_path))
    candidate_preferences.reset_cache()
    before_preferences = candidate_preferences.load_candidate_preferences()
    window = _window(qtbot, monkeypatch)
    monkeypatch.setattr(main.QFileDialog, "getExistingDirectory", lambda *_args: str(root))

    def accept_fit_options(dialog):
        dialog.findChild(QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(hearing_panel.HearingFitDialog, "exec", accept_fit_options)
    proposals, dialog_texts = [], []

    def inspect_real_result(dialog):
        qtbot.addWidget(dialog)
        proposals.append(dialog.proposal)
        dialog_texts.append(dialog.findChild(QPlainTextEdit).toPlainText())
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(
        hearing_panel.HearingCalibrationResultDialog, "exec", inspect_real_result
    )
    with managed_hearing_jobs(qtbot) as owned:
        owned.append(window)
        button = window.analytics_panel.hearing_csv_fit_button
        assert button.isEnabled()
        button.click()
        worker = window._hearing_worker
        assert worker is not None and window._hearing_action == "fit"
        qtbot.waitUntil(
            lambda: window._hearing_worker is None and len(proposals) == 1,
            timeout=60000,
        )

    proposal = proposals[0]
    assert proposal["fit_status"] == "passed"
    assert proposal["single_proposal"]
    assert proposal["candidate_report"] is None
    assert proposal["gate_updates"] == {}
    assert "Gewichtsentwurf – NICHT aktiv übernommen" in dialog_texts[0]
    assert "Aktive App-Gewichte blieben unverändert" in dialog_texts[0]
    assert not preference_path.exists()
    candidate_preferences.reset_cache()
    assert candidate_preferences.load_candidate_preferences() == before_preferences
    assert {path.name: path.read_bytes() for path in root.iterdir() if path.is_file()} == before_files
    assert window._hearing_pending_proposal is None
    assert not window._hearing_native_active
    assert "Vorschlag ist noch nicht produktiv übernommen" in window.analytics_panel.hearing_status.text()


@pytest.mark.parametrize("change", ["mutation", "creation", "removal"])
def test_csv_single_old_output_inventory_is_bound(tmp_path, change):
    from hpg_core.hearing_calibration import snapshot, verify_binding, _materialize
    root = _csv_single(tmp_path)
    old = root / "gewichte.json"
    if change != "creation":
        old.write_bytes(b"old")
    binding = snapshot(root, None, seed=1, genres=())
    op = tmp_path / "operation"
    op.mkdir()
    staged = _materialize(binding, op)
    assert not (staged / "gewichte.json").exists()
    if change == "removal":
        old.unlink()
    else:
        old.write_bytes(b"changed")
    with pytest.raises(ValueError):
        verify_binding(binding)


def test_csv_single_failed_real_fit_cannot_return_previous_output(tmp_path, monkeypatch):
    from hpg_core.hearing_calibration import compute_proposal, validate_proposal
    root = _csv_single(tmp_path)
    (root / "gewichte.json").write_text('{"old":true}')
    op = tmp_path / "operation"
    op.mkdir()
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(op / "child_preferences.json"))
    proposal = compute_proposal(root, None, operation_root=op, operation_id="1" * 32)
    validate_proposal(proposal)
    assert proposal["fit_status"] == "rejected"
    assert proposal["single_proposal"] is None
    assert not (op / "snapshot" / "gewichte.json").exists()
    assert (root / "gewichte.json").read_text() == '{"old":true}'


@pytest.mark.parametrize("cache_value", ["", "None", "missing.db"])
def test_csv_single_supplied_invalid_cache_is_not_ignored(tmp_path, cache_value):
    from hpg_core.hearing_calibration import snapshot
    root = _csv_single(tmp_path)
    with pytest.raises((ValueError, OSError)):
        snapshot(root, tmp_path / cache_value if cache_value == "missing.db" else cache_value, seed=1, genres=())


def test_source_single_without_cache_still_binds_originals(source_fixture):
    from hpg_core.hearing_calibration import snapshot, verify_binding
    root = _source_set(source_fixture)
    bound = snapshot(root, None, seed=1, genres=())
    assert bound["sources"]
    source_fixture[3].write_bytes(b"changed source")
    with pytest.raises(ValueError):
        verify_binding(bound)


def test_present_broken_source_manifest_never_falls_back_to_csv(tmp_path):
    from hpg_core.hearing_calibration import snapshot
    from hpg_core.hearing_sources import SOURCE_MANIFEST_NAME
    root = _csv_single(tmp_path)
    (root / SOURCE_MANIFEST_NAME).write_bytes(b"not a manifest")
    with pytest.raises(ValueError):
        snapshot(root, None, seed=1, genres=())


@pytest.mark.parametrize("mutation", ["cache_path", "cache", "sources", "source_marker", "candidate", "empty_file", "nonstring_file", "clip_binding"])
def test_csv_single_binding_exception_cannot_weaken_other_modes(tmp_path, monkeypatch, mutation):
    from hpg_core.hearing_calibration import compute_proposal, validate_proposal, _digest
    from hpg_core.hearing_sources import SOURCE_MANIFEST_NAME
    root = _csv_single(tmp_path)
    op = tmp_path / "operation"
    op.mkdir()
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(op / "child_preferences.json"))
    proposal = compute_proposal(root, None, operation_root=op, operation_id="1" * 32)
    bound = proposal["binding"]
    if mutation == "cache_path":
        bound["cache_path"] = str(tmp_path / "cache.db")
    elif mutation == "cache":
        bound["cache"] = {}
    elif mutation == "sources":
        bound["sources"] = []
    elif mutation == "source_marker":
        bound["files"][SOURCE_MANIFEST_NAME] = bound["files"]["merkmale.csv"]
    elif mutation == "empty_file":
        bound["files"][""] = bound["files"]["merkmale.csv"]
    elif mutation == "nonstring_file":
        bound["files"] = {7: bound["files"]["merkmale.csv"]}
    elif mutation == "clip_binding":
        bound["files"]["clips/old.wav"] = bound["files"]["merkmale.csv"]
    else:
        bound["mode"] = "kandidaten"
    proposal["proposal_sha256"] = _digest({k: v for k, v in proposal.items() if k != "proposal_sha256"})
    with pytest.raises(ValueError):
        validate_proposal(proposal)


def test_candidate_snapshot_cannot_drop_cache(candidate_set):
    from hpg_core.hearing_calibration import snapshot
    with pytest.raises(ValueError):
        snapshot(candidate_set[0], None, seed=1, genres=())


def test_source_single_proposal_cannot_drop_sources(source_fixture, tmp_path, monkeypatch):
    from hpg_core.hearing_calibration import validate_proposal, _digest
    proposal = _rejected_proposal(source_fixture, tmp_path, monkeypatch)
    proposal["binding"]["sources"] = {}
    proposal["proposal_sha256"] = _digest({k: v for k, v in proposal.items() if k != "proposal_sha256"})
    with pytest.raises(ValueError):
        validate_proposal(proposal)


def test_csv_single_supplied_valid_cache_remains_bound(tmp_path):
    from hpg_core.hearing_calibration import snapshot, verify_binding
    root = _csv_single(tmp_path)
    cache = tmp_path / "cache.db"
    cache.write_bytes(b"isolated cache")
    bound = snapshot(root, cache, seed=1, genres=())
    assert bound["cache_path"] == str(cache)
    assert bound["cache"] is not None
    cache.write_bytes(b"changed cache")
    with pytest.raises(ValueError):
        verify_binding(bound)


def _source_set(source_fixture):
    from hpg_core.hearing_sources import write_source_manifest
    root, _spec, sink, *_ = source_fixture
    write_source_manifest(root, "einzel", sink)
    return root


@pytest.mark.parametrize("changed", ["rating", "original", "cache"])
def test_binding_rejects_rating_and_original_mutation(source_fixture, tmp_path, changed):
    from hpg_core.hearing_calibration import snapshot, verify_binding
    root = _source_set(source_fixture)
    cache = tmp_path / "cache.db"
    cache.write_bytes(b"isolated cache")
    bound = snapshot(root, cache, seed=1, genres=())
    verify_binding(bound)
    target = root / "bewertung.csv" if changed == "rating" else source_fixture[3] if changed == "original" else cache
    target.write_bytes(target.read_bytes() + b"changed")
    with pytest.raises(ValueError):
        verify_binding(bound)


def _rejected_proposal(source_fixture, tmp_path, monkeypatch):
    from hpg_core.hearing_calibration import compute_proposal
    from tools import rate_transitions as rate
    root = _source_set(source_fixture)
    cache = tmp_path / "cache.db"
    cache.write_bytes(b"isolated cache")
    op = tmp_path / "operation"
    op.mkdir()
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(op / "child_preferences.json"))
    monkeypatch.setattr(rate, "befehl_fit", lambda _args: 1)
    proposal = compute_proposal(root, cache, operation_root=op, operation_id="1" * 32, seed=1)
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(tmp_path / "live.json"))
    return proposal


@pytest.mark.parametrize("mutation", ["operation", "mode", "seed", "sources", "cache", "audit", "state"])
def test_proposal_rejects_malformed_schema_even_with_recomputed_digest(source_fixture, tmp_path, monkeypatch, mutation):
    from hpg_core.hearing_calibration import validate_proposal, _digest
    proposal = _rejected_proposal(source_fixture, tmp_path, monkeypatch)
    if mutation == "operation":
        proposal["operation_id"] = 7
    elif mutation == "mode":
        proposal["binding"]["mode"] = []
    elif mutation == "seed":
        proposal["binding"]["seed"] = True
    elif mutation == "sources":
        next(iter(proposal["binding"]["sources"].values()))["size"] = False
    elif mutation == "cache":
        proposal["binding"]["cache"] = {}
    elif mutation == "audit":
        proposal["audit_passed"] = "yes"
    else:
        proposal["fit_status"] = []
    proposal["proposal_sha256"] = _digest({k: v for k, v in proposal.items() if k != "proposal_sha256"})
    with pytest.raises(ValueError):
        validate_proposal(proposal)


def test_proposal_parent_operation_identity_is_required(source_fixture, tmp_path, monkeypatch):
    from hpg_core.hearing_calibration import validate_proposal
    proposal = _rejected_proposal(source_fixture, tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        validate_proposal(proposal, expected_operation_id="2" * 32)


@pytest.mark.parametrize("mode,status", [("einzel", "passed"), ("einzel", "not_requested"), ("kandidaten", "passed")])
def test_proposal_rejects_impossible_mode_state(source_fixture, tmp_path, monkeypatch, mode, status):
    from hpg_core.hearing_calibration import validate_proposal, _digest
    proposal = _rejected_proposal(source_fixture, tmp_path, monkeypatch)
    proposal["binding"]["mode"] = mode
    proposal["fit_status"] = status
    proposal["proposal_sha256"] = _digest({k: v for k, v in proposal.items() if k != "proposal_sha256"})
    with pytest.raises(ValueError):
        validate_proposal(proposal)


@pytest.mark.parametrize("target_kind", ["existing", "music", "session", "preferences", "audio_suffix"])
def test_export_cannot_overwrite_or_write_into_source_and_state(source_fixture, tmp_path, monkeypatch, target_kind):
    from hpg_core.hearing_calibration import export_proposal
    proposal = _rejected_proposal(source_fixture, tmp_path, monkeypatch)
    targets = {"existing": tmp_path / "valuable.json", "music": source_fixture[3].parent / "report.json",
               "session": source_fixture[0] / "report.json", "preferences": tmp_path / "live.json",
               "audio_suffix": tmp_path / "report.wav"}
    target = targets[target_kind]
    if target_kind == "existing":
        target.write_bytes(b"valuable")
    before = target.read_bytes() if target.exists() else None
    with pytest.raises(ValueError):
        export_proposal(proposal, target)
    assert (target.read_bytes() if target.exists() else None) == before


def test_export_new_report_is_no_clobber(source_fixture, tmp_path, monkeypatch):
    from hpg_core.hearing_calibration import export_proposal
    proposal = _rejected_proposal(source_fixture, tmp_path, monkeypatch)
    target = tmp_path / "report.json"
    assert export_proposal(proposal, target) == target
    assert json.loads(target.read_bytes()) == json.loads(json.dumps(proposal))
    with pytest.raises(ValueError):
        export_proposal(proposal, target)
    assert not list(tmp_path.glob(".hpg-report-*.tmp"))


@pytest.mark.parametrize("name", ["extra.wav", "extra.mp3", "private.json", "extra.db"])
def test_snapshot_rejects_extra_files_before_copy(source_fixture, tmp_path, name):
    from hpg_core.hearing_calibration import snapshot
    root = _source_set(source_fixture)
    cache = tmp_path / "cache.db"
    cache.write_bytes(b"isolated cache")
    (root / name).write_bytes(b"valuable must remain")
    with pytest.raises(ValueError):
        snapshot(root, cache, seed=1, genres=())
    assert (root / name).read_bytes() == b"valuable must remain"


def test_stdout_buffer_is_bounded_in_bytes_and_entries():
    from hpg_core.hearing_calibration import _BoundedText
    stream = _BoundedText()
    stream.write("x" * 64000)
    for _ in range(10000):
        stream.write("overflow")
        stream.write("")
    assert len(stream.getvalue()) == 64000
    assert len(stream.parts) == 1


def test_calibration_setup_failure_is_reported_without_lost_signal(tmp_path, monkeypatch, qtbot):
    import tempfile
    from hpg_core.hearing_jobs import HearingCalibrationWorker
    def fail(**kwargs):
        raise OSError("synthetic temp setup failure")
    monkeypatch.setattr(tempfile, "mkdtemp", fail)
    worker = HearingCalibrationWorker(tmp_path, tmp_path / "cache.db")
    with qtbot.waitSignal(worker.completed, timeout=5000) as signal:
        worker.start()
    assert worker.wait(5000)
    assert not signal.args[0]["ok"]
    assert "synthetic temp setup failure" in signal.args[0]["output"]


def test_export_racing_target_preserves_foreign_bytes_and_cleans_owned_temp(source_fixture, tmp_path, monkeypatch):
    import os
    from hpg_core.hearing_calibration import export_proposal
    proposal = _rejected_proposal(source_fixture, tmp_path, monkeypatch)
    real_link = os.link
    target = tmp_path / "race.json"
    def racing_link(source, destination):
        Path(destination).write_bytes(b"foreign valuable data")
        return real_link(source, destination)
    monkeypatch.setattr(os, "link", racing_link)
    with pytest.raises(FileExistsError):
        export_proposal(proposal, target)
    assert target.read_bytes() == b"foreign valuable data"
    assert not list(tmp_path.glob(".hpg-report-*.tmp"))


def _waiting_calibration_child(connection, directory, cache, root, operation_id, fit, seed, genres):
    # Ausschliesslich synthetisches temporäres Audio als Cleanup-Vertragsfixture.
    import os
    import time
    import numpy as np
    import soundfile as sf
    sf.write(Path(root) / "synthetic-replay.wav", np.zeros(80), 8000)
    (Path(root) / "ready.json").write_text(json.dumps({"pid": os.getpid()}))
    while True:
        time.sleep(.1)


@pytest.mark.parametrize("termination", ["cancel", "timeout"])
def test_live_child_ends_before_own_temporary_audio_cleanup(tmp_path, monkeypatch, qtbot, termination):
    import multiprocessing
    import tempfile
    from hpg_core import hearing_calibration
    from hpg_core.hearing_jobs import HearingCalibrationWorker
    root = tmp_path / "owned-operation"
    root.mkdir()
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kwargs: str(root))
    monkeypatch.setattr(hearing_calibration, "calibration_child", _waiting_calibration_child)
    worker = HearingCalibrationWorker(tmp_path, tmp_path / "cache.db", timeout=2 if termination == "timeout" else 30)
    outputs = []
    worker.completed.connect(outputs.append)
    worker.start()
    qtbot.waitUntil(lambda: (root / "ready.json").exists(), timeout=10000)
    pid = json.loads((root / "ready.json").read_text())["pid"]
    assert (root / "synthetic-replay.wav").exists()
    if termination == "cancel":
        worker.request_cancel()
    qtbot.waitUntil(lambda: bool(outputs), timeout=10000)
    assert worker.wait(5000)
    assert not outputs[0]["ok"]
    assert outputs[0]["cancelled"] is (termination == "cancel")
    assert not root.exists()
    assert pid not in [child.pid for child in multiprocessing.active_children()]


def test_single_proposal_does_not_render_unneeded_audio(source_fixture, tmp_path, monkeypatch):
    from hpg_core.hearing_calibration import compute_proposal, validate_proposal
    from hpg_core import transition_renderer
    from tools import rate_transitions as rate
    root = _source_set(source_fixture)
    cache = tmp_path / "cache.db"
    cache.write_bytes(b"isolated cache")
    op = tmp_path / "operation"
    op.mkdir()
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(op / "child_preferences.json"))
    monkeypatch.setattr(transition_renderer, "render_transition_clip", lambda *_args, **_kwargs: pytest.fail("Einzel-Fit benoetigt kein Render-Audio"))
    def fit(args):
        (args.dir / "gewichte.json").write_text('{"diagnose":"synthetic service proof"}')
        return 0
    monkeypatch.setattr(rate, "befehl_fit", fit)
    proposal = compute_proposal(root, cache, operation_root=op, operation_id="1" * 32, seed=1)
    validate_proposal(proposal)
    assert proposal["fit_status"] == "passed"
    assert proposal["live_applied"] is False
    assert proposal["gate_updates"] == {}
    assert proposal["audit_passed"] is False
    assert not list(op.rglob("*.wav"))
    assert not (op / "child_preferences.json").exists()


def test_tampered_proposal_rejected_before_apply(source_fixture, tmp_path, monkeypatch):
    from hpg_core.hearing_calibration import compute_proposal, apply_proposal
    from tools import rate_transitions as rate
    root = _source_set(source_fixture)
    cache = tmp_path / "cache.db"
    cache.write_bytes(b"isolated cache")
    op = tmp_path / "operation"
    op.mkdir()
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(op / "child_preferences.json"))
    monkeypatch.setattr(rate, "befehl_fit", lambda _args: 1)
    proposal = compute_proposal(root, cache, operation_root=op, operation_id="1" * 32, seed=1)
    proposal["live_applied"] = True
    with pytest.raises(ValueError, match="veraendert"):
        apply_proposal(proposal)


def test_real_spawn_fit_rejection_leaves_parent_environment_unchanged(source_fixture, tmp_path, monkeypatch, qtbot):
    from hpg_core.hearing_jobs import HearingCalibrationWorker
    root = _source_set(source_fixture)
    cache = tmp_path / "cache.db"
    cache.write_bytes(b"isolated cache")
    live = tmp_path / "live-preferences.json"
    live.write_text('{"valuable":"untouched"}')
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(live))
    worker = HearingCalibrationWorker(root, cache, seed=1, timeout=30)
    with qtbot.waitSignal(worker.completed, timeout=35000) as signal:
        worker.start()
    assert worker.wait(5000)
    result = signal.args[0]
    assert result["ok"]
    assert result["proposal"]["fit_status"] == "rejected"
    assert not result["proposal"]["gate_updates"]
    assert live.read_text() == '{"valuable":"untouched"}'
    import os
    assert os.environ["HPG_CANDIDATE_PREFERENCES_FILE"] == str(live)
    assert "cleanup_warning" not in result


def test_calibration_cancel_before_start_returns_no_proposal(tmp_path, qtbot):
    from hpg_core.hearing_jobs import HearingCalibrationWorker
    worker = HearingCalibrationWorker(tmp_path, tmp_path / "missing.db")
    worker.request_cancel()
    with qtbot.waitSignal(worker.completed, timeout=5000) as signal:
        worker.start()
    assert worker.wait(5000)
    assert signal.args[0]["cancelled"]
    assert "proposal" not in signal.args[0]


def test_real_candidate_audit_fit_red_gates_returns_no_active_updates(ram_set):
    from tools import audit_candidate_set as audit
    from hpg_core.hearing_calibration import compute_proposal, apply_proposal
    # Gemeinsamer RAM-Service statt obsoletem Disk-Audit-Mock; echte Fit-Gates.
    root, cache, op, calls, _ = ram_set
    before = audit._fingerprint_tree(root)
    proposal = compute_proposal(root, cache, operation_root=op, operation_id="1" * 32, seed=1)
    assert proposal["audit_passed"] is True
    assert proposal["fit_status"] == "passed"
    assert proposal["gate_updates"] == {}
    assert proposal["live_applied"] is False
    assert proposal["diagnose"]
    assert proposal["candidate_report"]["diagnose"] == proposal["diagnose"]
    assert proposal["candidate_report"]["ergebnis"]
    assert set(proposal["candidate_report"]["counts"]) == {"clips", "reine", "ohne", "verworfen"}
    assert audit._fingerprint_tree(root) == before
    assert not (op / "child_preferences.json").exists()
    assert len(calls) == 1
    with pytest.raises(ValueError, match="gatebestandener"):
        apply_proposal(proposal)



def test_candidate_report_tampering_breaks_proposal_digest(ram_set):
    from copy import deepcopy
    from hpg_core.hearing_calibration import compute_proposal, validate_proposal
    root, cache, op, _calls, _unused = ram_set
    proposal = compute_proposal(root, cache, operation_root=op, operation_id="1" * 32, seed=1)
    changed = deepcopy(proposal)
    changed["candidate_report"]["counts"]["clips"] += 1
    with pytest.raises(ValueError, match="veraendert"):
        validate_proposal(changed)


def test_candidate_fit_dialog_displays_full_report(qtbot, ram_set):
    import json
    from PyQt6.QtWidgets import QPlainTextEdit
    from hpg_core.hearing_panel import HearingCalibrationResultDialog
    from hpg_core.hearing_calibration import compute_proposal

    root, cache, operation, _calls, _tracks = ram_set
    proposal = compute_proposal(root, cache, operation_root=operation, operation_id="1" * 32, seed=1)
    dialog = HearingCalibrationResultDialog(proposal)
    qtbot.addWidget(dialog)
    report_text = dialog.findChild(QPlainTextEdit).toPlainText()
    assert "Ergebnis und Freigabe je Genre" in report_text
    assert "Train-/Holdout-Tracks" in report_text
    assert "Konfidenzintervalle" in report_text
    assert "Neue Gewichte" in report_text
    assert "VOLLSTÄNDIGER MASCHINENLESBARER FITBERICHT" in report_text
    assert json.dumps(proposal["candidate_report"], ensure_ascii=False, indent=2) in report_text


def test_candidate_audit_dialog_separates_replay_from_fit(qtbot, ram_set):
    from PyQt6.QtWidgets import QPlainTextEdit
    from hpg_core.hearing_panel import HearingAuditResultDialog
    from hpg_core.hearing_calibration import compute_proposal

    root, cache, operation, _calls, _tracks = ram_set
    proposal = compute_proposal(root, cache, operation_root=operation, operation_id="1" * 32, fit=False, seed=1)
    dialog = HearingAuditResultDialog(proposal)
    qtbot.addWidget(dialog)
    text = dialog.findChild(QPlainTextEdit).toPlainText()
    assert "Replay gegen aktuellen Renderer" in text
    assert "keinen Fit berechnet" in text
    assert "Build-Bindung" in text and "Cache-Bindung" in text
    assert proposal["audit_passed"] and proposal["fit_status"] == "not_requested"


def test_candidate_audit_dialog_rejects_fit_proposal(qtbot, ram_set):
    from hpg_core.hearing_panel import HearingAuditResultDialog
    from hpg_core.hearing_calibration import compute_proposal

    root, cache, operation, _calls, _tracks = ram_set
    proposal = compute_proposal(root, cache, operation_root=operation, operation_id="1" * 32, fit=True, seed=1)
    with pytest.raises(ValueError, match="ohne Fit"):
        HearingAuditResultDialog(proposal)


def test_three_note_result_dialog_labels_atomic_apply_confirmation(qtbot, ram_set):
    from PyQt6.QtWidgets import QPlainTextEdit
    from hpg_core.hearing_panel import HearingCalibrationResultDialog
    from hpg_core.hearing_calibration import compute_proposal

    root, cache, operation, _calls, _tracks = ram_set
    proposal = compute_proposal(root, cache, operation_root=operation, operation_id="1" * 32, seed=1)
    proposal["candidate_report"]["dreinoten"] = True
    from hpg_core.candidate_preferences import GEWICHT_SCHLUESSEL
    weights = {key: 0.1 for key in GEWICHT_SCHLUESSEL}
    proposal["candidate_report"]["gate_updates"] = {"Psytrance": weights}
    proposal["gate_updates"] = proposal["candidate_report"]["gate_updates"]
    from hpg_core.hearing_calibration import _digest
    proposal["proposal_sha256"] = _digest({key: value for key, value in proposal.items() if key != "proposal_sha256"})
    dialog = HearingCalibrationResultDialog(proposal, confirm_apply=True)
    qtbot.addWidget(dialog)
    text = dialog.findChild(QPlainTextEdit).toPlainText()
    assert "BESTÄTIGUNG" in text
    assert "kandidaten_harmonic_weight" in text
    assert "Gated Dreinoten-Gewichte übernehmen" in dialog.apply_button.text()
