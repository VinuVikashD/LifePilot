from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "register_lifepilot_toast_shortcut.ps1"
)


def test_shortcut_loader_uses_queried_ipersistfile_vtable_not_coclass_dispatch():
    source = SCRIPT.read_text(encoding="utf-8")

    assert 'Guid("0000010B-0000-0000-C000-000000000046")' in source
    assert "[PreserveSig] int Load(" in source
    assert 'Query(instance, "0000010B-0000-0000-C000-000000000046"' in source
    assert "Marshal.QueryInterface(unknown, ref id, out result)" in source
    assert "Method<PersistLoad>(p, 5)(p, path, mode)" in source
    assert "[LifePilot.ShellLinkNative]::Load($link, $Path, 0)" in source

    # Guard against the PowerShell dispatch that caused the reported runtime error.
    assert "$persist.Load(" not in source
