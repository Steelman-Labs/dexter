// The pending D-Bus request carries the previous result. Its reply is the next
// command. Only the unique D-Bus connection that loaded this script can reply.
const service = __SERVICE__;

function rect(g) {
    return {x: Math.round(g.x), y: Math.round(g.y), w: Math.round(g.width), h: Math.round(g.height)};
}

function visible(w) {
    return !w.hidden && !w.minimized && !w.deleted &&
        (!w.desktops || !w.desktops.length || w.desktops.some(d => d.id === workspace.currentDesktop.id)) &&
        (!w.activities || !w.activities.length || w.activities.indexOf(workspace.currentActivity) >= 0);
}

function info(w) {
    return {
        uuid: String(w.internalId), title: String(w.caption), cls: String(w.resourceClass),
        pid: w.pid, active: !!w.active, minimized: !!w.minimized, visible: visible(w),
        output: w.output ? w.output.name : null, frame: rect(w.frameGeometry),
        client: rect(w.clientGeometry || w.frameGeometry)
    };
}

function check(w, cmd) {
    if (!w.active || !visible(w)) return {error: "target window lost focus"};
    const r = rect(w.clientGeometry || w.frameGeometry);
    if (Object.keys(r).some(key => r[key] !== cmd.rect[key])) return {error: "target window geometry changed"};
    const point = cmd.cursor ? workspace.cursorPos : cmd.point;
    if (point) {
        if (point.x < r.x || point.y < r.y || point.x >= r.x + r.w || point.y >= r.y + r.h)
            return {error: "point outside target window"};
        // X11 supplies the window hit by the server's input shape test.
        // windowAt alone treats click-through X11 tooltips as blockers.
        const hit = cmd.xid && typeof workspace.getClient === "function"
            ? workspace.getClient(cmd.xid)
            : workspace.windowAt({x: point.x, y: point.y}, 1)[0];
        if (!hit || String(hit.internalId) !== cmd.uuid)
            return {error: "target window covered at pointer"};
    }
    return {};
}

function execute(cmd) {
    switch (cmd.op) {
    case "ping": return {};
    case "cursor": return {x: Math.round(workspace.cursorPos.x), y: Math.round(workspace.cursorPos.y)};
    case "outputs": return {outputs: workspace.screens.map(s => Object.assign(
        rect(s.geometry), {name: s.name, scale: s.devicePixelRatio || 1}
    ))};
    case "windows": {
        // KWin may label passive layer-shell surfaces as regular windows.
        const targets = workspace.stackingOrder.filter(w =>
            (w.normalWindow || w.dialog) && !(w.wantsInput === false && w.skipSwitcher && w.skipTaskbar)
        );
        return {windows: targets.map(info)};
    }
    }
    const w = workspace.windowList().find(win => String(win.internalId) === cmd.uuid);
    if (!w) return {error: "target window disappeared"};
    switch (cmd.op) {
    case "check":
        return check(w, cmd);
    case "focus":
        w.minimized = false;
        workspace.activeWindow = w;
        workspace.raiseWindow(w);
        break;
    case "move":
        if (w.tile) w.tile = null;
        if (w.fullScreen) w.fullScreen = false;
        if (w.maximizeMode) w.setMaximize(false, false);
        w.frameGeometry = {x: cmd.rect.x, y: cmd.rect.y, width: cmd.rect.w, height: cmd.rect.h};
        break;
    case "minimize":
        w.minimized = cmd.value;
        break;
    default:
        return {error: "unknown request"};
    }
    return {};
}

function poll(result) {
    callDBus(service, "/Dexter", "org.dexter.KWin", "Poll", JSON.stringify(result), function (reply) {
        if (!reply) return;
        let next;
        try {
            next = execute(JSON.parse(reply));
        } catch (e) {
            next = {error: String(e)};
        }
        poll(next);
    });
}

poll({});
