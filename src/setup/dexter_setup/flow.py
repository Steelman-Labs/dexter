from dataclasses import dataclass
from enum import Enum

from dexter_client.address import SELF_HOSTED_SCHEMES, ServerAddress
from dexter_setup.settings import DEFAULT_OWN_URL, HOSTED_URL, SavedSetup, Settings

MODEL_WITHOUT_URL = (
    "DEXTER_MODEL is set, and DEXTER_SERVER_URL is not. The model applies to the hosted API. "
    "Set DEXTER_SERVER_URL to it, or unset DEXTER_MODEL."
)


class Source(Enum):
    ENVIRONMENT = "environment"
    SAVED = "saved"
    NONE = "none"


class ServerChoice(Enum):
    THIS_COMPUTER = "this computer"
    OWN = "own server"
    HOSTED = "hosted API"


class InvalidInput(ValueError):
    pass


@dataclass(frozen=True)
class Configuration:
    source: Source
    address: ServerAddress | None
    runs_here: bool
    error: str | None
    local_device: str | None = None


@dataclass(frozen=True)
class Selection:
    address: ServerAddress
    runs_here: bool
    local_device: str | None = None


def load_configuration(settings: Settings, saved: SavedSetup) -> Configuration:
    if settings.server_url is None and settings.model is not None:
        return Configuration(Source.ENVIRONMENT, None, False, MODEL_WITHOUT_URL)
    if settings.server_url is not None:
        try:
            address = ServerAddress(settings.server_url, settings.api_key, settings.model)
        except ValueError as error:
            return Configuration(Source.ENVIRONMENT, None, False, str(error))
        return Configuration(Source.ENVIRONMENT, address, False, None)
    try:
        address = saved.load()
        runs_here = saved.runs_here() if address is not None else False
        local_device = saved.local_device() if runs_here else None
    except ValueError as error:
        return Configuration(Source.SAVED, None, False, str(error))
    if address is None:
        return Configuration(Source.NONE, None, False, None)
    return Configuration(Source.SAVED, address, runs_here, None, local_device)


def server_choices(*, local_supported: bool) -> list[ServerChoice]:
    own_or_hosted = [ServerChoice.OWN, ServerChoice.HOSTED]
    return [ServerChoice.THIS_COMPUTER, *own_or_hosted] if local_supported else own_or_hosted


def this_computer_address(device: str | None = None) -> Selection:
    return Selection(ServerAddress(DEFAULT_OWN_URL, None), runs_here=True, local_device=device)


def own_address(url: str, key: str | None) -> Selection:
    url = url.strip()
    if not url.startswith(SELF_HOSTED_SCHEMES):
        raise InvalidInput(
            f"{url!r} does not start with ws:// or wss://. For the hosted API, pick {ServerChoice.HOSTED.value!r}."
        )
    try:
        return Selection(ServerAddress(url, key or None), runs_here=False)
    except ValueError as error:
        raise InvalidInput(str(error)) from error


def hosted_address(key: str) -> Selection:
    key = key.strip()
    if not key:
        raise InvalidInput("The key is empty. Paste the key you got from Steelman.")
    return Selection(ServerAddress(HOSTED_URL, key), runs_here=False)


def commit(saved: SavedSetup, current: Configuration, selection: Selection | None) -> Configuration:
    if selection is None:
        return current
    if current.source is Source.ENVIRONMENT:
        raise ValueError(
            "The server is set by DEXTER_SERVER_URL in the environment. Change it there and restart the MCP."
        )
    saved.save(selection.address, runs_here=selection.runs_here, local_device=selection.local_device)
    return Configuration(Source.SAVED, selection.address, selection.runs_here, None, selection.local_device)
