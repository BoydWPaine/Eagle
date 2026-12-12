"""File logging: INFO is appended to eagle.log; DEBUG is not."""

from __future__ import annotations

import logging

from eagle.__main__ import main


def test_file_log_writes_info_and_drops_debug(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root = logging.getLogger()
    previous_handlers = list(root.handlers)
    previous_level = root.level
    for handler in previous_handlers:
        root.removeHandler(handler)
    try:
        code = main(["--config", str(tmp_path / "missing.yaml")])
        assert code == 1
        log = logging.getLogger("eagle.logging_test")
        log.info("info-marker")
        log.debug("debug-marker")
        for handler in list(root.handlers):
            handler.flush()
        written = (tmp_path / "eagle.log").read_text(encoding="utf-8")
        assert "info-marker" in written
        assert "INFO" in written
        assert "debug-marker" not in written
        console = capsys.readouterr().err
        assert "info-marker" in console
        assert "debug-marker" not in console
        files = [handler for handler in root.handlers if isinstance(handler, logging.FileHandler)]
        streams = [handler for handler in root.handlers if type(handler) is logging.StreamHandler]
        assert len(files) == 1
        assert files[0].mode == "a"
        assert files[0].encoding == "utf-8"
        assert len(streams) == 1
        assert root.level == logging.INFO
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            if isinstance(handler, logging.FileHandler):
                handler.close()
        root.setLevel(previous_level)
        for handler in previous_handlers:
            root.addHandler(handler)
