from __future__ import annotations

import json

from .const import (
    APP_STATE_NOT_INSTALLED,
    APP_STATE_RUNNING,
    APP_STATE_STOPPED,
    CLOSE_LAST_BUNDLE_IDS,
    OSASCRIPT_PATH,
    PARALLELS_BUNDLE_ID,
)
from .exceptions import ValidationError
from .models import AppInfo, validate_bundle_id
from .ssh_client import MacSSHClient

JXA_DISCOVER_SCRIPT = r"""
ObjC.import("AppKit");
ObjC.import("Foundation");

const fm = $.NSFileManager.defaultManager;
const home = ObjC.unwrap($.NSHomeDirectory());
const searchRoots = ["/Applications", home + "/Applications", "/System/Applications"];
const excludedPrefixes = ["/System/Library/", "/System/Volumes/", "/usr/", "/bin/", "/sbin/"];
const excludedIds = new Set([
  "com.apple.finder",
  "com.apple.dock",
  "com.apple.loginwindow",
  "com.apple.WindowManager",
  "com.apple.controlcenter",
  "com.apple.notificationcenterui",
  "com.apple.SystemUIServer",
  "com.apple.Spotlight",
  "com.apple.campo",
  "com.parallels.vm"
]);

function isExcludedPath(p) {
  for (const pref of excludedPrefixes) {
    if (p.startsWith(pref)) return true;
  }
  const parent = p.endsWith(".app") ? p.slice(0, -4) : p;
  return parent.includes(".app/") || parent.includes(".pvm/");
}

function isExcludedId(bid) {
  return !bid || excludedIds.has(bid) || bid.startsWith("com.parallels.winapp.");
}

const runningById = {};
const wsApps = ObjC.unwrap($.NSWorkspace.sharedWorkspace.runningApplications);
for (let i = 0; i < wsApps.length; i++) {
  const a = wsApps[i];
  const pol = Number(a.activationPolicy);
  if (pol !== 0 && pol !== 1) continue;
  if (Boolean(a.terminated)) continue;
  const bid = ObjC.unwrap(a.bundleIdentifier) || "";
  const path = a.bundleURL ? (ObjC.unwrap(a.bundleURL.path) || "") : "";
  if (isExcludedId(bid) || isExcludedPath(path)) continue;
  runningById[bid] = {
    name: ObjC.unwrap(a.localizedName) || "",
    path: path
  };
}

function scanDir(dir, depth, out) {
  if (depth > 3) return;
  const isDir = Ref();
  if (!fm.fileExistsAtPathIsDirectory(dir, isDir) || !isDir[0]) return;
  const items = ObjC.unwrap(fm.contentsOfDirectoryAtPathError(dir, null)) || [];
  for (let i = 0; i < items.length; i++) {
    const item = ObjC.unwrap(items[i]);
    if (item.startsWith(".")) continue;
    const full = dir + "/" + item;
    if (item.endsWith(".app")) {
      out.push(full);
    } else {
      scanDir(full, depth + 1, out);
    }
  }
}

const appsById = {};
for (const root of searchRoots) {
  const bundles = [];
  scanDir(root, 0, bundles);
  for (const appPath of bundles) {
    if (isExcludedPath(appPath)) continue;
    const plist = $.NSDictionary.dictionaryWithContentsOfFile(appPath + "/Contents/Info.plist");
    if (!plist || plist.isNil()) continue;
    const bid = ObjC.unwrap(plist.objectForKey("CFBundleIdentifier")) || "";
    if (typeof bid !== "string" || isExcludedId(bid) || appsById[bid]) continue;
    const disp = ObjC.unwrap(plist.objectForKey("CFBundleDisplayName")) || ObjC.unwrap(plist.objectForKey("CFBundleName")) || appPath.split("/").pop().replace(/\.app$/, "");
    const runInfo = runningById[bid];
    appsById[bid] = {
      name: (runInfo && runInfo.name) ? runInfo.name : String(disp),
      bundle_id: bid,
      path: appPath,
      running: Boolean(runInfo)
    };
  }
}

for (const bid of Object.keys(runningById)) {
  if (!appsById[bid] && runningById[bid].path.endsWith(".app")) {
    const p = runningById[bid].path;
    const n = runningById[bid].name || p.split("/").pop().replace(/\.app$/, "");
    appsById[bid] = { name: n, bundle_id: bid, path: p, running: true };
  }
}

JSON.stringify({ applications: Object.values(appsById) });
""".strip()

def build_app_states_jxa(bundle_ids: list[str]) -> str:
    bids_json = json.dumps([validate_bundle_id(b) for b in bundle_ids])
    return (
        'ObjC.import("AppKit");'
        f"const targetIds = {bids_json};"
        "const ws = $.NSWorkspace.sharedWorkspace;"
        "const wsApps = ObjC.unwrap(ws.runningApplications);"
        "const runningSet = new Set();"
        "for (let i = 0; i < wsApps.length; i++) {"
        "  const a = wsApps[i];"
        "  if (Boolean(a.terminated)) continue;"
        "  const bid = ObjC.unwrap(a.bundleIdentifier);"
        '  if (typeof bid === "string" && bid.length > 0) runningSet.add(bid);'
        "}"
        "const states = {};"
        "for (const bid of targetIds) {"
        "  if (runningSet.has(bid)) { states[bid] = 'running'; continue; }"
        "  const url = ws.URLForApplicationWithBundleIdentifier(bid);"
        "  states[bid] = (url && !url.isNil()) ? 'stopped' : 'not_installed';"
        "}"
        "JSON.stringify({ states: states });"
    )


class AppDiscovery:
    """Discover installed and running macOS applications via JXA over SSH."""

    @staticmethod
    def parse_discovery_payload(raw_stdout: str) -> dict[str, AppInfo]:
        try:
            data = json.loads(raw_stdout)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"Invalid discovery JSON: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("applications"), list):
            raise ValidationError("Discovery payload missing 'applications' list")

        apps: dict[str, AppInfo] = {}
        for item in data["applications"]:
            if not isinstance(item, dict):
                raise ValidationError("Invalid application entry")
            name = item.get("name")
            bundle_id = item.get("bundle_id")
            path = item.get("path")
            running = item.get("running")
            if (
                not isinstance(name, str)
                or not name
                or not isinstance(bundle_id, str)
                or not isinstance(path, str)
                or type(running) is not bool
            ):
                raise ValidationError(f"Malformed application entry: {item}")
            validate_bundle_id(bundle_id)
            apps[bundle_id] = AppInfo(
                name=name,
                bundle_id=bundle_id,
                path=path,
                running=running,
                handler="parallels" if bundle_id == PARALLELS_BUNDLE_ID else "standard",
                close_last=bundle_id in CLOSE_LAST_BUNDLE_IDS,
                installed=True,
            )
        return apps

    @staticmethod
    def parse_app_states_payload(raw_stdout: str, expected_ids: list[str]) -> dict[str, str]:
        try:
            data = json.loads(raw_stdout)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"Invalid app states JSON: {exc}") from exc
        states_obj = data.get("states") if isinstance(data, dict) else None
        if not isinstance(states_obj, dict):
            raise ValidationError("Malformed app states payload")
        allowed = {APP_STATE_RUNNING, APP_STATE_STOPPED, APP_STATE_NOT_INSTALLED}
        parsed: dict[str, str] = {}
        for bid in expected_ids:
            val = states_obj.get(bid)
            if not isinstance(val, str) or val not in allowed:
                raise ValidationError(f"Invalid app state for {bid}: {val!r}")
            parsed[bid] = val
        return parsed

    async def discover_apps(self, ssh: MacSSHClient, timeout: float = 15.0) -> dict[str, AppInfo]:
        res = await ssh.run(f"{OSASCRIPT_PATH} -l JavaScript -", timeout=timeout, stdin_data=JXA_DISCOVER_SCRIPT)
        return self.parse_discovery_payload(res.stdout)

    async def get_app_states(self, ssh: MacSSHClient, bundle_ids: list[str], timeout: float = 15.0) -> dict[str, str]:
        if not bundle_ids:
            return {}
        script = build_app_states_jxa(bundle_ids)
        res = await ssh.run(f"{OSASCRIPT_PATH} -l JavaScript -", timeout=timeout, stdin_data=script)
        return self.parse_app_states_payload(res.stdout, bundle_ids)
