// dshcu KWin bridge: long-poll command loop between the compositor and the dshcu daemon.
//
// KWin scripts cannot own D-Bus names and have no timers, so the direction is inverted:
// this script calls org.dshcu.Bridge.NextCommand, the daemon answers with work, the result
// goes back through Report, and the loop starts again.  Every wait is a D-Bus round trip,
// so an idle bridge costs nothing.

const SERVICE = "org.dshcu.Bridge";
const PATH = "/org/dshcu/Bridge";
const IFACE = "org.dshcu.Bridge";

function windowInfo(w) {
    const g = w.frameGeometry;
    let output = null;
    try { output = w.output ? w.output.name : null; } catch (e) { output = null; }
    return {
        uuid: String(w.internalId),
        title: String(w.caption || ""),
        cls: String(w.resourceClass || ""),
        pid: w.pid || 0,
        active: !!w.active,
        minimized: !!w.minimized,
        x: g.x, y: g.y, w: g.width, h: g.height,
        output: output,
        desktop: w.desktops && w.desktops.length ? w.desktops[0].x11DesktopNumber : -1,
        normal: !!w.normalWindow,
        keepAbove: !!w.keepAbove,
    };
}

function findByUuid(uuid) {
    const list = workspace.windowList();
    for (let i = 0; i < list.length; i++) {
        if (String(list[i].internalId) === uuid) return list[i];
    }
    return null;
}

function report(payload) {
    callDBus(SERVICE, PATH, IFACE, "Report", JSON.stringify(payload), function () {});
}

function execute(cmd) {
    const op = cmd.op;
    const arg = cmd.args || {};
    if (op === "ping") return { pong: true };
    if (op === "list") {
        const out = [];
        const list = workspace.windowList();
        for (let i = 0; i < list.length; i++) {
            const info = windowInfo(list[i]);
            info.stack = i;
            out.push(info);
        }
        return { windows: out, active: workspace.activeWindow ? String(workspace.activeWindow.internalId) : null,
                 cursor: { x: workspace.cursorPos.x, y: workspace.cursorPos.y } };
    }
    if (op === "outputs") {
        const out = [];
        for (let i = 0; i < workspace.screens.length; i++) {
            const s = workspace.screens[i];
            out.push({ name: s.name, x: s.geometry.x, y: s.geometry.y,
                       w: s.geometry.width, h: s.geometry.height, scale: s.devicePixelRatio });
        }
        return { outputs: out, virtual: { w: workspace.virtualScreenSize.width, h: workspace.virtualScreenSize.height } };
    }
    const w = arg.uuid ? findByUuid(arg.uuid) : null;
    if (arg.uuid && !w) return { error: "no such window: " + arg.uuid };
    switch (op) {
    case "activate":
        detachFromTiles(w);
        workspace.activeWindow = w;
        return { ok: !!w.active };
    case "deactivate":
        workspace.activeWindow = null;
        return { ok: workspace.activeWindow === null };
    case "move":
        detachFromTiles(w);
        w.frameGeometry = { x: arg.x, y: arg.y, width: w.frameGeometry.width, height: w.frameGeometry.height };
        return { rect: windowInfo(w) };
    case "resize":
        detachFromTiles(w);
        w.frameGeometry = { x: w.frameGeometry.x, y: w.frameGeometry.y, width: arg.w, height: arg.h };
        return { rect: windowInfo(w) };
    case "geometry":
        detachFromTiles(w);
        w.frameGeometry = { x: arg.x, y: arg.y, width: arg.w, height: arg.h };
        return { rect: windowInfo(w) };
    case "keepAbove":
        w.keepAbove = !!arg.value;
        return { ok: !!w.keepAbove };
    case "minimize":
        w.minimized = true;
        return { ok: true };
    case "unminimize":
        w.minimized = false;
        return { ok: true };
    case "info":
        return { window: windowInfo(w) };
    default:
        return { error: "unknown op: " + op };
    }
}

// A tiled or maximized window ignores geometry writes, so clear those states first.
function detachFromTiles(w) {
    try { if (w.tile) w.tile = null; } catch (e) {}
    try { if (w.maximizeMode !== 0) w.setMaximize(false, false); } catch (e) {}
    try { if (w.fullScreen) w.fullScreen = false; } catch (e) {}
}

function poll() {
    callDBus(SERVICE, PATH, IFACE, "NextCommand", "", function (reply) {
        if (reply === undefined || reply === null || reply === "") {
            // The daemon is gone; stop rather than spin.
            return;
        }
        let result;
        try {
            const cmd = JSON.parse(reply);
            result = execute(cmd);
            result.id = cmd.id;
        } catch (e) {
            result = { error: String(e) };
        }
        report(result);
        poll();
    });
}

poll();
print("DEXCU bridge started");