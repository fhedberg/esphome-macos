# macOS agent configuration

Use [agent.yaml](examples/agent.yaml) as a starting point. The component
requires `host:` and an explicit `api.encryption.key`. A keyless provisioning
block is rejected. Load just `macos_agent` when Bluetooth is unnecessary.
The [managed example](examples/managed.yaml) shows how to combine it with
the four Bluetooth components.

## Setup and upgrades

Follow the [quick start](README.md#quick-start) to run the agent from a
normal user account. The agent can check MDM enrollment and visible
profiles. Enrollment, profile deployment and remote erase require a separate
[MDM service](https://support.apple.com/guide/deployment/intro-to-device-management-depc0aadd3fe/web).

The initializer creates a private, ignored `examples/secrets.yaml` once. If
that file already exists, preserve it and check for `mac_node`, `mac_identity`
and `mac_api_key`. Give each Mac its own identity and key. To enable the
managed example, review its controls and substitute `examples/managed.yaml`
in the run command. Grant Bluetooth access when prompted. Run one of these
examples at a time. Ctrl+C stops a foreground run.

## Connect Home Assistant

1. Under **Settings → Devices & services**, add **ESPHome** by the Mac's IP
   address on TCP port `6053`. Host devices may require manual setup.
2. Enter the value of `mac_api_key` as the [encryption key](https://www.home-assistant.io/integrations/esphome/).
   Keep the key and compiled executable private. Any client with the key can
   operate every enabled control. Restrict access to trusted clients.
3. Check **Agent Healthy**, **Last Inventory** and **Policy Status**. Press
   **Refresh Inventory** to repeat the checks. The managed example also
   appears in Home Assistant's Bluetooth advertisement monitor.

Upgrading a proxy in place? Keep its `esphome.name` and `host.mac_address`
as `mac_node` and `mac_identity`. Stop the previous process before starting
the agent. An existing plaintext connection needs the new API key.

## Run at login

Stop any foreground or manually backgrounded process first. The optional
[service tool](tools/service.py) compiles the chosen config and installs it
as a per-user LaunchAgent. Run the install command again to update it.

```bash
.venv/bin/python tools/service.py preview
.venv/bin/python tools/service.py install examples/managed.yaml
.venv/bin/python tools/service.py status
```

Remove it with `.venv/bin/python tools/service.py uninstall`. This preserves
the checkout, secrets and local records. The service runs while logged in
and restarts after an exit. It cannot respond while the Mac is asleep.
Keep the checkout and virtual environment at their original paths. Python
helpers are read from disk on the running Mac, so treat changes to those
files as changes to the installed agent.

## Choose what to publish

Each field under `live`, `inventory` or `status` is an optional ESPHome entity.
Use a mapping such as `cpu_usage: {name: CPU Usage}`. Normal entity options
like `id`, filters and automations are available for the relevant entity type.

| Group | Fields |
| --- | --- |
| Live system | `cpu_usage`, `memory_usage`, `disk_usage` (%), `disk_free` (GiB), `uptime` (seconds), `load_average` (one minute) |
| Live power | `battery_level` (%), `charging`, `external_power` |
| Live session | `screen_locked`, `idle_time` (seconds), `active_app`, `console_user`, `volume_level`, `muted`, `microphone_active`, `camera_active` |
| Live network | `network_interface` and `ip_address` for the default IPv4 route, which can be a VPN |
| Inventory hardware | `computer_name`, `serial_number`, `model`, `architecture`, `processor`, `cpu_cores`, `memory_total`, `disk_total` (GiB), `battery_cycles`, `battery_health` (%), `battery_condition` |
| Inventory software | `os_version`, `os_build`, `apps_installed`, `profiles_installed`, `pending_updates`, `last_update_scan`, `last_backup` |
| Inventory security | `filevault`, `firewall`, `gatekeeper`, `sip`, `mdm_enrolled`, `automatic_enrollment`, `automatic_checks` |
| Inventory policy | `last_check_in`, `compliant`, `policy_status`, `remediation_status` |
| Status | `agent_healthy`, `last_action`, `action_success` |

The agent reads configured power, network, volume, mute, lock, user,
active app, microphone and camera states at startup and on wake. It listens
for macOS changes between those snapshots, groups notifications arriving
within 80 ms and publishes only the values that changed. The volume control
uses the same listener. No extra YAML is required.

Use **External Power** to detect a connected charger. **Charging** reports
whether the battery is taking a charge. macOS can delay or pause charging
while the Mac stays plugged in. Both states and **Battery** come from the
same battery reading.

CPU, memory, load, disk space, uptime and idle time use timed samples
(`update_interval`, 5s–1h, default 30s). Individual properties also use
this interval if the Mac or device lacks a supported notification.
Inventory runs once at startup and repeats after each `inventory_interval`
(1min–7d, default 1h). Manual refreshes leave that schedule unchanged.
`agent_healthy` reflects successful helper jobs and listener health. A missing battery,
unreadable plist or unavailable OS feature can still leave one sensor unknown.

The Mac reads the local Software Update cache. Compare the count with
`last_update_scan` before using it. `automatic_checks` describes scheduled
checks, independently of automatic installation. The app count covers
top-level bundles in /Applications, /System/Applications, ~/Applications
and their Utilities folders. The profile list is limited to the running
account's view. Time Machine access can require additional permissions.

The screen lock flag relies on session dictionary behavior that can change
across macOS versions. Camera and default input activity use device running
flags only. They capture no media and cannot tell whether someone is in a
meeting. Active app, account name, serial number and IP address are omitted
from the supplied examples. Consider who can see Home Assistant history
before enabling sensitive data.

## Define a baseline

Place this under the existing `macos_agent` block, merging the inventory
keys with your existing ones. Replace the sample profile ID and app paths
with values for your deployment.

```yaml
inventory:
  compliant: {name: Compliant}
  policy_status: {name: Policy Status}
  remediation_status: {name: Remediation Status}
policy:
  minimum_os: "15.5"
  minimum_free_gib: 15
  require_filevault: true
  require_firewall: true
  require_sip: true
  require_gatekeeper: true
  require_automatic_checks: true
  require_mdm_enrolled: true
  required_profiles: [org.example.wifi]
  notify_on_failure: true
  # Optional. Create and review this Shortcut on the Mac first.
  # remediation_shortcut: "Review Mac policy"
  cooldown_hours: 24
applications:
  - path: /Applications/Firefox.app
    requirement: required
    minimum_version: "140.0"
    installed: {name: Firefox Installed}
    version: {name: Firefox Version}
    compliant: {name: Firefox Policy}
    launch: {name: Open Firefox}
  - path: /Applications/Legacy.app
    requirement: forbidden
```

A failed rule sets **Compliant** to false. With no failures, incomplete
evidence or an empty baseline yields unknown. A passing result requires
at least one evaluated rule and every rule to pass. False or omitted
`require_*` settings skip that check. Rules use the configured path for
each app. A moved or renamed app is outside that rule. `optional` permits
absence and still checks a specified minimum version when installed. Versions
use Python packaging version ordering. Unparseable installed versions are
unknown. `app_0` and `profile_0` in the report refer to the first list entries.

Notifications and remediation are off by default. Only startup and periodic
checks can run a configured remediation Shortcut. At least one failure and
no unknown rules are required. The agent records each attempt before invoking
the Shortcut, then waits 1–720 hours (default 24) before another attempt.
A manual refresh only reevaluates the baseline. Verify the effect on the next
check. A Shortcut can have significant side effects, so review it locally.

## Controls and self-service

Add only the buttons you need. `volume` is a number from 0 to 100. The
agent reads back the Mac's actual level. Shortcuts receive no remote
arguments. Configuration changes require recompiling the host program.

```yaml
controls:
  refresh: {name: Refresh Inventory}
  lock_screen: {name: Lock Screen}
  sleep_display: {name: Sleep Display}
  sleep_mac: {name: Sleep Mac}
  mute: {name: Mute}
  unmute: {name: Unmute}
  volume: {name: System Volume}
  open_updates: {name: Open Software Update}
  start_backup: {name: Start Time Machine}
  restart: {name: Request Restart}
  shutdown: {name: Request Shutdown}
shortcuts:
  - shortcut: "Start Focus Mode"
    button: {name: Start Focus Mode}
```

Restart and shutdown require approval at the Mac within 25 seconds. Lock
uses Control-Command-Q via System Events. Accessibility, Automation or
Bluetooth permissions can differ between Terminal and launchd. Run as the
logged-in user. OS actions refuse root execution. Success indicates that a
request was accepted. Check the resulting sensor or inventory to verify the
effect. Sleeping the Mac interrupts the agent and Bluetooth.

To offer a local flat package, add `installer` to an application entry.
Replace the digest with the exact 64 hex digits from a trusted source.
The path must be absolute. No URL or command can be supplied over the API.

```yaml
applications:
  - path: /Applications/Example.app
    requirement: optional
    installer:
      path: /Users/Shared/Example.pkg
      sha256: !secret example_pkg_sha256
      button: {name: Install Example}
```

The helper stages a private copy, checks its SHA-256 digest, runs
`pkgutil --check-signature` and asks Gatekeeper to assess it. If accepted,
macOS Installer opens for local review and authorization. The result means
Installer opened. Refresh inventory after completing installation. Staged
copies remain in the node's local directory until removed.

## Local records and recovery

The agent stores records under
`~/Library/Application Support/ESPHome Mac/<node>/` with private permissions.

- `audit: true` (default) records check-ins and action results in
  `audit.jsonl`. Rotation retains one previous file at about 1 MiB.
  Records identify operations, not individual Home Assistant users.
- `save_inventory: true` writes an atomic `inventory.json` snapshot with
  configured facts, rule results, app names, bundle IDs, versions and visible
  profile identifiers. Only configured entities are exposed over ESPHome.
- `remediation.json` stores the most recent automatic attempt time when a
  remediation Shortcut is configured.

The event listener runs independently of inventory, timed readings and
controls. It sends a heartbeat every 30 seconds without reading sensors.
If it exits or goes silent for 90 seconds, the agent marks its readings
unknown and restarts the listener after five seconds.

Other Python jobs time out after 60 seconds. One additional action can wait up to 15
seconds. New slider requests replace a pending volume change. If busy, retry
after the active job finishes. A failed inventory job clears stale readings.
Press **Refresh Inventory** to retry. Check the Python environment, helper
paths, directory permissions and login session if failures persist.

`python_executable` and `helper_path` override build-time absolute paths.
Keep `agent.py`, `events.py`, `policy.py` and `probes.py` together. Protect the checkout,
virtual environment, build output and key as carefully as the installed
agent. For several Macs, distribute the reviewed YAML and generate unique
secrets locally on each one.
