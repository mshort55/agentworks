from pathlib import Path


def test_remove_does_not_delete_an_unowned_directory(tmp_path: Path) -> None:
    from tools.local import Environment

    local_env = Environment(tmp_path)
    local_env.root.mkdir(mode=0o700, parents=True)
    existing = local_env.root / "important"
    existing.write_text("preserve")
    try:
        local_env.run("remove")
    except ValueError as exc:
        assert "unowned" in str(exc)
    else:
        raise AssertionError("Expected refusal for an unowned directory")
    assert existing.read_text() == "preserve"
