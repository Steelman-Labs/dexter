from dataclasses import replace

import anyio

from dexter_client import KeyRefusal, ServerAddress, ServerNotFound, discover, hosted_models, verify_address
from dexter_client.address import API_SCHEME, SELF_HOSTED_SCHEMES
from dexter_client.discovery import CheckHostedKey, ListModels, Probe
from dexter_mcp.config import (
    CANCELLED,
    CHANGE_DISPLAY_CHOICE,
    CHOICE_TEXT,
    CONNECT_FORM,
    EMPTY_KEY,
    HOSTED_ACCESS_FORM,
    HOSTED_ACCESS_TEXT,
    HOSTED_CHOICE,
    HOSTED_KEY_TEXT,
    INTEL_CHOICE,
    JOIN_CHOICE,
    KEY_FORM,
    MODEL_TEXT,
    OWN_CHOICE,
    THIS_MAC_CHOICE,
    URL_FORM,
    URL_TEXT,
)
from dexter_mcp.forms import Ask, with_note
from dexter_mcp.waitlist import JoinWaitlist, ask_to_join
from dexter_setup.flow import InvalidInput, Selection, own_address, this_computer_address
from dexter_setup.settings import DEFAULT_OWN_URL, HOSTED_URL, INTEL_GPU
from vla_client.session import ModelInfo

DEFAULT_MARK = " (default)"


class SetupCancelled(Exception):
    def __init__(self) -> None:
        super().__init__(CANCELLED)


class DisplayChange:
    pass


def model_label(model: ModelInfo) -> str:
    return f"{model.name}{DEFAULT_MARK}" if model.default else model.name


def choice_text(choices: list[str]) -> str:
    named = ", ".join(repr(choice) for choice in choices[:-1])
    return f"{CHOICE_TEXT} Pick {named} or {choices[-1]!r}."


class SetupFlow:
    def __init__(
        self,
        ask: Ask,
        probe: Probe,
        check_key: CheckHostedKey,
        join: JoinWaitlist,
        list_models: ListModels = hosted_models,
        *,
        offer_this_computer: bool,
        offer_display_change: bool = False,
        local_note: str | None = None,
        intel_note: str | None = None,
    ) -> None:
        self.ask = ask
        self.probe = probe
        self.check_key = check_key
        self.join = join
        self.list_models = list_models
        self.local_note = local_note
        self.intel_note = intel_note
        self.local_choice = f"{THIS_MAC_CHOICE} (NVIDIA)" if intel_note is not None else THIS_MAC_CHOICE
        self.choices = [self.local_choice] if offer_this_computer else []
        if intel_note is not None:
            self.choices.append(INTEL_CHOICE)
        self.choices.extend([OWN_CHOICE, HOSTED_CHOICE])
        if offer_display_change:
            self.choices.append(CHANGE_DISPLAY_CHOICE)
        self.requested_email: str | None = None

    async def run(self, note: str | None = None) -> Selection | DisplayChange:
        where = {
            "type": "object",
            "properties": {
                "server": {
                    "type": "string",
                    "title": "Where Dexter-1 runs",
                    "enum": self.choices,
                    "default": self.choices[0],
                }
            },
            "required": ["server"],
        }
        while True:
            text = choice_text(self.choices)
            if self.local_note is not None:
                text = f"{text} {self.local_choice}: {self.local_note}"
            if self.intel_note is not None:
                text = f"{text} {INTEL_CHOICE}: {self.intel_note}"
            answer = await self.ask(with_note(note, text), where)
            if answer["server"] not in self.choices:
                raise InvalidInput("Select one of the available servers.")
            if answer["server"] == CHANGE_DISPLAY_CHOICE:
                return DisplayChange()
            if answer["server"] == self.local_choice:
                return this_computer_address()
            if answer["server"] == INTEL_CHOICE:
                return this_computer_address(INTEL_GPU)
            if answer["server"] != HOSTED_CHOICE:
                return await self.own()
            access = await self.ask(HOSTED_ACCESS_TEXT, HOSTED_ACCESS_FORM)
            if access["access"] != JOIN_CHOICE:
                return await self.hosted()
            self.requested_email = await ask_to_join(self.ask, self.join)
            note = f"Request sent. We will reply to {self.requested_email}. Until then, pick another server."

    async def hosted(self) -> Selection:
        key = await self.ask_key(HOSTED_KEY_TEXT, None)
        address = await self.verified(HOSTED_URL, key)
        models = await anyio.to_thread.run_sync(lambda: self.list_models(address))
        model = await self.ask_model(models)
        return Selection(replace(address, model=model), runs_here=False)

    async def ask_model(self, models: list[ModelInfo]) -> str | None:
        if not models:
            raise InvalidInput("The Steelman API lists no models.")
        labels = {model_label(model): model for model in models}
        default = next((label for label, model in labels.items() if model.default), next(iter(labels)))
        form = {
            "type": "object",
            "properties": {"model": {"type": "string", "title": "Model", "enum": list(labels), "default": default}},
            "required": ["model"],
        }
        picked = labels[(await self.ask(MODEL_TEXT, form))["model"]]
        return None if picked.default else picked.name

    async def own(self) -> Selection:
        found = await anyio.to_thread.run_sync(lambda: discover(DEFAULT_OWN_URL, None, probe=self.probe))
        if found.found or found.needs_key:
            offer = f"A Dexter-1 server runs at {DEFAULT_OWN_URL}. Connect to it?"
            if (await self.ask(offer, CONNECT_FORM))["connect"]:
                if found.found:
                    return Selection(ServerAddress(DEFAULT_OWN_URL, None), runs_here=False)
                return Selection(await self.verified(DEFAULT_OWN_URL, None), runs_here=False)
            return await self.typed_url(None)
        return await self.typed_url(f"No Dexter-1 server answers at {DEFAULT_OWN_URL}: {found.detail}.")

    async def typed_url(self, note: str | None) -> Selection:
        while True:
            url = (await self.ask(with_note(note, URL_TEXT), URL_FORM))["url"].strip()
            if not url.startswith(SELF_HOSTED_SCHEMES):
                note = f"{url!r} does not start with ws:// or wss://. For the hosted API, pick {HOSTED_CHOICE!r}."
                continue
            try:
                own_address(url, None)
            except InvalidInput as error:
                note = str(error)
                continue
            try:
                return Selection(await self.verified(url, None), runs_here=False)
            except ServerNotFound as error:
                note = f"No Dexter-1 server answers at {error.url}: {error.detail}."

    async def ask_key(self, text: str, note: str | None) -> str:
        while True:
            key = (await self.ask(with_note(note, text), KEY_FORM))["key"].strip()
            if key:
                return key
            note = EMPTY_KEY

    async def ask_replacement(self, refusal: KeyRefusal, *, refused_a_key: bool) -> str:
        if refusal.url.startswith(API_SCHEME):
            return await self.ask_key(HOSTED_KEY_TEXT, "The Steelman API refused this key.")
        text = f"The Dexter-1 server at {refusal.url} needs a key. Enter the key it was started with."
        return await self.ask_key(text, "The server refused this key." if refused_a_key else None)

    async def verified(self, url: str, key: str | None) -> ServerAddress:
        asked = []

        def replace_key(refusal: KeyRefusal) -> str | None:
            refused_a_key = key is not None or bool(asked)
            asked.append(refusal)
            return anyio.from_thread.run(lambda: self.ask_replacement(refusal, refused_a_key=refused_a_key))

        def verify() -> ServerAddress:
            return verify_address(url, key, replace_key, probe=self.probe, check_hosted=self.check_key)

        return await anyio.to_thread.run_sync(verify)

