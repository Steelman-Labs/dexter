import sys

from dexter_mcp.mouse_mode import MouseMode

SERVER_NAME = "dexter"
DISTRIBUTION = "dexter-mcp"
SETUP_FROM_ENVIRONMENT = (
    "DEXTER_SERVER_URL is set in the environment of this MCP, so setup is off. "
    "Change DEXTER_SERVER_URL, DEXTER_API_KEY and DEXTER_MODEL there and restart the MCP."
)
NO_FORMS = (
    "Dexter-1 is not set up, and this MCP client cannot show setup forms. Set DEXTER_SERVER_URL, and DEXTER_API_KEY when it "
    "is needed, and DEXTER_MODEL to pick a hosted model, in the environment of the dexter-mcp command. Then restart the MCP."
)
THIS_MAC_UNSUPPORTED = (
    "The saved setup runs Dexter-1 on this Mac, and this Mac cannot run it. It needs Apple silicon and macOS 14 or later. "
    "Call setup to pick another server."
)
THIS_MAC_DONE = (
    "Dexter-1 is set up to run on this Mac. The first act installs the server and downloads the model, about 6 GB. "
    "That can take several minutes. Later starts take seconds."
)
LOGGER_NAMES = (
    "dexter_client",
    "dexter_adapter_mac",
    "dexter_adapter_windows",
    "dexter_adapter_linux",
    "dexter_setup",
    "dexter_mcp",
    "vla_client",
)
LOG_RETENTION_S = 7 * 24 * 3600
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
WAITLIST_URL = "https://demo.steelmanlabs.com/waitlist"
WAITLIST_TIMEOUT_S = 15.0
SHOWN_SIDE = 1280
IMAGE_MAX_SIDE = 2576
IMAGE_MAX_TOKENS = 4784
IMAGE_TOKEN_SIDE = 28
KEY_REFUSED_TEXT = (
    "The server refused the API key. Call setup to enter a new key. "
    "If DEXTER_API_KEY is set in the environment of the dexter-mcp command, change it there instead and restart the MCP."
)
TOOK_CONTROL_TEXT = (
    "the user took control of the mouse. Ask the user before you go on. Then call close, and the next act opens a new "
    "session"
)
LOST_MOUSE_SUFFIX = "Ask the user before you go on. Then call close, and the next act opens a new session"
NO_RESTART_TEXT = "If macOS offers Quit & Reopen, choose Later. Dexter-1 needs no restart."
RECONNECT_TEXT = (
    "Accessibility is on, but this running MCP started before it was on and cannot move the mouse yet. "
    "Reconnect the dexter MCP: in Claude Code, run /mcp, pick dexter and choose Reconnect. The conversation stays. "
    "Then call act again."
)
CHANGE_DISPLAY_CHOICE = "Change the shared display"
DISPLAY_CHANGED = "The saved display choice is cleared. The next act asks the desktop which display to share."
LOCAL_UNSUPPORTED_TEXT = "The saved setup runs Dexter-1 on this computer, and this computer cannot run it. Call setup to pick another server."

SWITCHED_FORM = {
    "type": "object",
    "properties": {"switched_on": {"type": "boolean", "title": "I switched it on", "default": True}},
    "required": ["switched_on"],
}
JOIN_CHOICE = "Join the waitlist"
NO_THANKS_CHOICE = "No thanks"
HAVE_KEY_CHOICE = "I have a key"
HOSTED_CHOICE = "Steelman hosted API, Dexter-1 4B"
OWN_CHOICE = "My own server"
THIS_MAC_CHOICE = "This Mac"
HOSTED_ACCESS_FORM = {
    "type": "object",
    "properties": {
        "access": {
            "type": "string",
            "title": "Steelman API key",
            "enum": [HAVE_KEY_CHOICE, JOIN_CHOICE],
            "default": HAVE_KEY_CHOICE,
        }
    },
    "required": ["access"],
}
WAITLIST_OFFER_FORM = {
    "type": "object",
    "properties": {
        "waitlist": {
            "type": "string",
            "title": "Waitlist",
            "enum": [JOIN_CHOICE, NO_THANKS_CHOICE],
            "default": JOIN_CHOICE,
        }
    },
    "required": ["waitlist"],
}
WAITLIST_FORM = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "title": "Name"},
        "work_email": {"type": "string", "title": "Work email"},
        "use_case": {"type": "string", "title": "What do you want to test?"},
    },
    "required": ["name", "work_email", "use_case"],
}
KEY_FORM = {
    "type": "object",
    "properties": {"key": {"type": "string", "title": "Key"}},
    "required": ["key"],
}
CONNECT_FORM = {
    "type": "object",
    "properties": {"connect": {"type": "boolean", "title": "Connect to it", "default": True}},
    "required": ["connect"],
}
URL_FORM = {
    "type": "object",
    "properties": {"url": {"type": "string", "title": "Server URL"}},
    "required": ["url"],
}
HOSTED_ACCESS_TEXT = (
    "The Steelman hosted API runs Dexter-1 4B. It needs a Steelman API key, and keys go out through a waitlist. "
    f"Do you have a key? Pick {HAVE_KEY_CHOICE!r} or {JOIN_CHOICE!r}."
)
WAITLIST_OFFER_TEXT = (
    "You have tried Dexter-1. Steelman runs a waitlist for the bigger Dexter-1 4B API. Join it? "
    f"Pick {JOIN_CHOICE!r} or {NO_THANKS_CHOICE!r}."
)
WAITLIST_OFFER_AFTER_POINTERS = 15
WAITLIST_TEXT = "Tell us who you are. We will reply by email."
CHOICE_TEXT = "Set up Dexter-1. Where does the Dexter-1 model run?"
HOSTED_KEY_TEXT = "Paste your Steelman API key. It goes to the Dexter-1 MCP and the macOS Keychain, not to Claude."
MODEL_TEXT = "Pick the model for the hosted API. The default is the model the API uses when you pick none."
EMPTY_FIELD = "Fill in every field."
URL_TEXT = "Enter the URL of your Dexter-1 server, such as ws://host:8765/ws."
EMPTY_KEY = "The key is empty."
CANCELLED = "Setup was cancelled. Nothing was saved."

DEFAULT_WAIT_S = 10.0
MOUSE_INTRO = "model moves the real mouse for pointer actions, and you can also click, drag, move and scroll by pixel yourself."
LOCAL_INSTRUCTIONS = """ For explicitly model-free work, open with local_only=true and
use raw actions. Call close before switching modes."""
DIRECT_INSTRUCTIONS = """- click, drag, move, scroll: raw mouse input at x and y, which are pixels of the frame in the last result you got. Use
the pointer first. Use raw actions only for a target where a pointer action failed. click takes button left or right
and count 1 to 3. scroll takes notches, and negative notches scroll down.
"""
ACT_DESCRIPTION = r"""Open the session with no actions. Read the returned frame before sending a batch.
{}
Use a fresh ID per step. This drag example fits the 1280x920 Playground. Measure view on your own frame.
{"actions":[{"id":"milk","tool":"pointer","instruction":"Drag \"Buy milk\" onto \"Fix the bike\"","view":{"relative_to":"frame","x":228,"y":40,"w":492,"h":340}}],"wait_until":"idle"}
By default act returns on the first update. Use wait_until=idle to wait for the batch, bounded by wait_s.
Poll with {} while work remains. Retry a held step with the same ID. If a released gesture missed, use a new ID.
Use inspect=true to list windows. On KDE select a window in a separate idle call."""
POINTER_GUIDANCE = (
    "Describe one gesture in English. Start with a verb, quote visible labels exactly in their original language "
    "and omit the final period. For a drag, name both the item and a visible destination."
)
POINTER_END = (
    "Use release for a click or drag. It stops at the first button release. "
    "A released result only means the button went up. Verify the effect in the frame. "
    "Use status for gestures such as scrolling that may have no release. It waits for the model to report "
    "complete or impossible. Timeouts fail with status. A scroll alone can end at timeout with release."
)
INSTRUCTIONS = f"""Use the act tool to click, drag, type and scroll on this Mac's real screen. You plan and watch. A GUI VLA
{MOUSE_INTRO}

The first act opens the session. Send it with no actions, because it refuses them: no frame came yet. It returns at
the first news, or after wait_s, with the displays, the visible windows with their numbers and a frame. Plan the first
batch from that frame and send it in the next act. It plays the moment the session is ready. The news "session ready"
names the model when the server reports it. If the session ends before it is ready, the news says so and lists the
queued steps that did not play. Use setup with check=true to diagnose a missing model. Start the configured local
server or ask the user to start a remote server.{LOCAL_INSTRUCTIONS}

Work in batches. One act holds every action the next part of the task needs, in order. A batch can cross screens:
name a control that an earlier action of the batch opens by its visible label. Give every action an id that is new in
the session. The next action plays as soon as the previous one ends.

Action kinds:
- pointer: the VLA operates the mouse for clicks, drags, drawing and scrolling. {POINTER_GUIDANCE}
{POINTER_END}
Its result names each press and scroll the model made, in pixels of the frame. A pointer action fails and holds the
batch when the model says impossible, when it ends with no press and no scroll, or when it times out with a button
held. With end "status", every timeout fails. Set needs_input false for a hover, which never presses. A press outside
the pointer's view fails the action before it reaches the screen.
{DIRECT_INSTRUCTIONS}- type: types text into the app in front. Set sensitive=true for private text to suppress previews and action echoes.
- key: presses keys together, such as ["cmd", "a"] for a shortcut or ["enter"] for one key. An unknown key name
refuses the whole act, and none of it plays.
- wait: holds the batch for some seconds, such as while a page loads. With still_s it ends early once the screen has
changed and then stayed still for that many seconds. It never runs longer than seconds.

By default act returns on the first news or after wait_s. With wait_until="idle", it waits until the batch
finishes, is held or paused, or reaches wait_s. Poll with act while work remains. Each reply includes the completed
actions, what is playing, the queue and the newest frame.
The batch plays on while you read it. The frame shows what you name as watch: a window number or a screen area in
points. Both watch and view accept relative_to="frame" for pixels of the last image. The defaults are the selected
window or main display. The server may expand the model crop. A pointer press or scroll outside view holds the batch.
Keep the target and a distinguishing label in view. For drags include the full path and both ends.
Batch predictable steps. Check the frame before a step that depends on where a previous gesture landed.

Steer the batch with act:
- An action with a queued id rewrites that action. An action with a new id is added after the queue.
- remove drops queued ids. stop empties the queue and stops the playing action.
- A playing action cannot be rewritten or removed. Use a new id to repeat a completed action.

A pointer timeout or an impossible verdict holds the batch, just like any other failed action.
The actions after it wait. Look at the frame. An act with no actions
and no remove keeps the hold. The next act with actions or remove lets the batch go on from the head of its queue: send
the failed action again by its id to retry or rewrite it, or remove it to skip it. A new action you add then plays after
the failed one.

macOS can end the screen capture when another app stops its own screen recording. The news then says "screen capture
restarted", and the session goes on. A pointer action that played then fails with "screen capture restarted" and holds
the batch: send it again by its id. If it fails that way on every try, tell the user that another app keeps
recording the screen. When the capture cannot come back, the session fails with "screen capture lost".
Call close, then act to start a new session. If the text says Screen Recording is off, ask the user to switch it on
first.

type and key go to the app in front. Check the app name in the menu bar of the last frame before them. A click on the
target window gives it focus first.

Call close when done. A session that ends, for example at the server's idle time, stays until you call close. Then the
next act opens a new session. When the user moves the mouse for a second while a batch plays, the session ends and
the news says the user took control. Ask the user before you close it and act again.

With DEXTER_SERVER_URL set, setup only supports check=true. Otherwise setup can configure the server in forms.
The act that opens a session walks the user through the macOS permissions
in forms when one is off. No restart is needed. Once the user has played enough pointer actions, one close asks the
user in a form whether to join the waitlist.
"""
ID_PATTERN = r"^[A-Za-z0-9_-]{1,40}$"
WATCH_DESCRIPTION = (
    "Choose the image returned to you. Use a window ID, KDE selector or rectangle in screen points. "
    "Set relative_to=frame for pixels of the last image. Defaults to the selected window or main display. "
    "Use pointer.view separately to aim the model."
)
OPENING_TAKES_NO_ACTIONS = (
    "the first act opens the session and takes no actions, because no frame came yet. Send act with no actions, then "
    "plan the batch from its frame"
)
NO_FRAME = "click, drag, move and scroll take pixels of the last frame, and no frame came yet. Send act without them first"
PIXEL_X = "x in pixels of the last frame."
PIXEL_Y = "y in pixels of the last frame."
NAMED_KEYS = ("enter", "esc", "tab", "backspace", "delete", "space", "up", "down", "left", "right", "cmd", "shift", "ctrl", "alt")
KEYS_DESCRIPTION = f'Such as ["cmd", "a"]. A key is one character or a pynput Key name, such as {", ".join(NAMED_KEYS)}.'

ON_WINDOWS = sys.platform == "win32"
ON_LINUX = sys.platform.startswith("linux")
WINDOWS_INSTRUCTION_CHANGES = (
    ("on this Mac's real screen.", "on this PC's real screen."),
    ('such as ["cmd", "a"] for a shortcut', 'such as ["ctrl", "a"] for a shortcut'),
    (
        """macOS can end the screen capture when another app stops its own screen recording. The news then says "screen capture
restarted", and the session goes on. A pointer action that played then fails with "screen capture restarted" and holds
the batch: send it again by its id. If it fails that way on every try, tell the user that another app keeps
recording the screen. When the capture cannot come back, the session fails with "screen capture lost".
Call close, then act to start a new session. If the text says Screen Recording is off, ask the user to switch it on
first.""",
        """When Windows ends the screen capture, for example because the display changed, the session fails with "screen
capture lost". Call close, then act to start a new session. Windows keeps the lock screen and UAC prompts out of the
frames and out of reach, and it drops input to apps that run as administrator unless this MCP does too.""",
    ),
    (
        "Check the app name in the menu bar of the last frame before them.",
        "Check in the last frame which window is in front before them.",
    ),
    (
        """The act that opens a session walks the user through the macOS permissions
in forms when one is off. No restart is needed. """,
        "",
    ),
)
LINUX_INSTRUCTION_CHANGES = (
    ("on this Mac's real screen.", "on this computer's real screen."),
    ('such as ["cmd", "a"] for a shortcut', 'such as ["ctrl", "a"] for a shortcut'),
    (
        WINDOWS_INSTRUCTION_CHANGES[2][0],
        """When the desktop ends the screen capture, the session fails with "screen capture lost". Call close, then act to
start a new session. On Wayland the desktop asks the user to share a display at the first act, and the user can pick
another display with setup.""",
    ),
    (WINDOWS_INSTRUCTION_CHANGES[3][0], WINDOWS_INSTRUCTION_CHANGES[3][1]),
    (WINDOWS_INSTRUCTION_CHANGES[4][0], ""),
)


def with_changes(text: str, changes: tuple[tuple[str, str], ...]) -> str:
    for old, new in changes:
        if text.count(old) != 1:
            raise ValueError(f"the change of {old[:50]!r} matches {text.count(old)} times, not once")
        text = text.replace(old, new)
    return text


MAC_INSTRUCTIONS = INSTRUCTIONS
if ON_WINDOWS:
    INSTRUCTIONS = with_changes(MAC_INSTRUCTIONS, WINDOWS_INSTRUCTION_CHANGES)
    THIS_MAC_CHOICE = "This PC"
    THIS_MAC_UNSUPPORTED = (
        "The saved setup runs Dexter-1 on this PC, and this PC cannot run it. It needs an NVIDIA GPU and its driver. "
        "Call setup to pick another server."
    )
    THIS_MAC_DONE = (
        "Dexter-1 is set up to run on this PC's NVIDIA GPU. The first act installs the server and downloads the model, "
        "about 6 GB. That can take several minutes. Later starts take about half a minute."
    )
    HOSTED_KEY_TEXT = (
        "Paste your Steelman API key. It goes to the Dexter-1 MCP and the Windows Credential Manager, not to Claude."
    )
    KEYS_DESCRIPTION = (
        f'Such as ["ctrl", "a"]. A key is one character or a pynput Key name, such as {", ".join(NAMED_KEYS)}. '
        "cmd is the Windows key. A letter, digit or unshifted punctuation mark names its key on a US keyboard, "
        "whatever the keyboard layout."
    )
elif ON_LINUX:
    INSTRUCTIONS = with_changes(MAC_INSTRUCTIONS, LINUX_INSTRUCTION_CHANGES) + """
On KDE use act with inspect=true for window IDs. Use window=<id> in a separate idle act to focus and select
the target. Check the returned frame before sending actions. Use window={"op":"release"} to clear the selection.
For a Wayland terminal use type with paste="terminal". On Linux both enter and Return mean the Enter key.
"""
    THIS_MAC_CHOICE = "This computer"
    THIS_MAC_UNSUPPORTED = LOCAL_UNSUPPORTED_TEXT
    THIS_MAC_DONE = (
        "Dexter-1 is set up to run on this computer's NVIDIA GPU. The first act installs the server and downloads the "
        "model, about 6 GB. That can take several minutes. Later starts take about half a minute."
    )
    HOSTED_KEY_TEXT = "Paste your Steelman API key. It goes to the Dexter-1 MCP and the system keyring, not to Claude."
    KEYS_DESCRIPTION = (
        f'Such as ["ctrl", "a"]. A key is one character or a pynput Key name, such as {", ".join(NAMED_KEYS)}. '
        "cmd is the Super key. Return is an alias for enter."
    )


def instructions_for(mode: MouseMode) -> str:
    if mode is MouseMode.AUTO:
        return INSTRUCTIONS
    changes = (
        (MOUSE_INTRO, "model moves the real mouse for pointer actions. " + mode.guidance),
        (LOCAL_INSTRUCTIONS, ""),
    )
    if mode is MouseMode.VLA_ONLY:
        changes += ((DIRECT_INSTRUCTIONS, ""),)
    return with_changes(INSTRUCTIONS, changes)
