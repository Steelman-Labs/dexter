// KWin reads the workspace. The portal handles capture and input.
const service = __SERVICE__;
const ids = new Map();

function rect(g) {
    return {x: Math.round(g.x), y: Math.round(g.y), w: Math.round(g.width), h: Math.round(g.height)};
}

function visible(w) {
    return !w.hidden && !w.minimized && !w.deleted &&
        (w.normalWindow || w.dialog || w.popupMenu || w.popupWindow) &&
        (!w.desktops.length || w.desktops.some(d => d.id === workspace.currentDesktop.id)) &&
        (!w.activities.length || w.activities.includes(workspace.currentActivity));
}

function info(w) {
    const uuid = String(w.internalId);
    if (!ids.has(uuid)) ids.set(uuid, ids.size + 1);
    return {id: ids.get(uuid), owner: String(w.resourceClass), title: String(w.caption),
            rect: rect(w.clientGeometry || w.frameGeometry)};
}

function read(op) {
    switch (op) {
    case "ping": return {};
    case "cursor": return {x: Math.round(workspace.cursorPos.x), y: Math.round(workspace.cursorPos.y)};
    case "outputs": return {outputs: workspace.screens.map(s => rect(s.geometry))};
    case "windows": return {windows: workspace.stackingOrder.filter(visible).reverse().map(info)};
    case "focus": return {rect: workspace.activeWindow ? rect(workspace.activeWindow.frameGeometry) : null};
    default: throw new Error("unknown KWin query");
    }
}

function poll(result) {
    callDBus(service, "/Dexter", "org.dexter.KWin", "Poll", JSON.stringify(result), function (op) {
        if (!op) return;
        try {
            poll(read(op));
        } catch (error) {
            poll({error: String(error)});
        }
    });
}

poll({});
