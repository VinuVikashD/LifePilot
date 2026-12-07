# LifePilot Windows desktop notifications

Persistent route-monitoring jobs can opt in to Windows notifications separately
from opting in to monitoring. Both options are unchecked by default. The in-app
scheduler uses the existing monitoring comparison thresholds; unchanged checks do not
create alerts, and an active alert condition is deduplicated. A configurable
cooldown (`TRAFFIC_NOTIFICATION_COOLDOWN_MINUTES`, default `30`) limits repeat
submissions for distinct or recurring conditions.

The in-app scheduler submits Windows toast notifications through the built-in PowerShell
WinRT APIs, so no Python notification package is required. Notifications require
Windows desktop notifications to be enabled and an interactive signed-in user
session. The scheduler runs inside the Streamlit process; it does not need Task
Scheduler. A logged-off/background session cannot display a desktop toast.
Windows toast activation may also require a Start Menu shortcut registered with
the app identity `LifePilot.RouteMonitor`. The scheduler reports submission errors
and stores a sanitized failure status; successful submission cannot prove that
Windows displayed the toast or that the user saw it.
When PowerShell returns an error, LifePilot includes its exit code plus a short
sanitized error line and HRESULT when present. It omits PowerShell script lines,
paths, supplied toast text, coordinates, and secret-like values. A successful
process exit confirms submission only, not visible delivery.

Before submitting, the sender reads the Windows `ToastNotifier.Setting` value.
LifePilot compares the documented enum value numerically (`Enabled` is `0`)
and reports a specific blocked state (`DisabledForApplication`,
`DisabledForUser`, `DisabledByGroupPolicy`, or `DisabledByManifest`) rather than
collapsing every case into “Notifications disabled.” This check does not change
Windows settings or bypass a user or system block. If Windows Settings does not
list LifePilot, the status from the manual test is needed before choosing a next
step; do not add registry values speculatively.

The sender's AppUserModelID matches the ID assigned to the Start Menu shortcut.
Microsoft's desktop-toast requirements call for a Start Menu shortcut with an
AppUserModelID and for passing that ID to `CreateToastNotifier`; the existing
registration helper verifies those values. No additional registry registration
is part of this project setup.

The standalone one-shot worker remains available for manual use, but the Streamlit
application now runs persistent checks itself while its process is running. No
scheduled task is required for periodic monitoring.
The TomTom API key remains server-side in the project's `.env` file and is never
included in alert text or notification diagnostics.

## Registering the shortcut AppUserModelID

If toast activation requires registering the shortcut identity, run
`scripts/register_lifepilot_toast_shortcut.ps1` from **Windows PowerShell 5.1**
under your normal signed-in account. The helper creates a uniquely named
temporary shortcut in your per-user Start Menu, sets `System.AppUserModel.ID`
to `LifePilot.RouteMonitor` before saving, then reopens it and verifies the
target, arguments, working directory, and ID through Windows Shell properties.
It obtains `IPersistFile`, `IShellLinkW`, and `IPropertyStore` by calling
`IUnknown::QueryInterface` and invokes their `PreserveSig` vtable entries via
typed delegates. In particular, `IPersistFile.Load` uses the interface IID
`0000010B-0000-0000-C000-000000000046` and slot 5 (after the three `IUnknown`
slots); it is never invoked as a method on the Shell Link coclass RCW. The same
approach is used for saving and the other Shell interfaces to avoid Windows
PowerShell 5.1's coclass method dispatch behavior.
It also checks that the existing shortcut has the expected worker command
before proceeding. It does not touch the registry, Task Scheduler, or monitoring
database, and it does not send a notification or call TomTom.

From the project directory, run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\register_lifepilot_toast_shortcut.ps1
```

Review the printed verification. The helper only backs up and replaces the
existing `LifePilot Route Monitor.lnk` after you type uppercase `Y`; any other
answer leaves the original untouched and removes the temporary shortcut. The
backup is kept next to it with a timestamped `.backup-*.lnk` name. To roll back,
substitute the backup path printed by the helper:

```powershell
Copy-Item -LiteralPath "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\LifePilot Route Monitor.backup-YYYYMMDD-HHMMSS.lnk" -Destination "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\LifePilot Route Monitor.lnk" -Force
```

The script intentionally does not retry with elevation. If Windows denies
`IPropertyStore.SetValue`, `IPropertyStore.Commit`, or the temporary
`IPersistFile.Save`, it stops and reports that operation and its HRESULT; the
pre-existing shortcut remains unchanged. This helper has not been run as part
of repository testing, so shortcut registration and toast visibility still
need manual verification on the target Windows 11 account.
