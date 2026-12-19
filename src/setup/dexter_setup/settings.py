import json
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from dexter_client.address import ServerAddress
from dexter_setup.credentials import Credential

SETUP_FILE = "server.json"
API_KEY_ACCOUNT = "api-key"
RUNS_HERE = "runs_here"
LOCAL_DEVICE = "local_device"
INTEL_GPU = "intel-arc"
MODEL = "model"
HOSTED_URL = "https://api.steelmanlabs.com"
DEFAULT_OWN_URL = "ws://127.0.0.1:8765/ws"


class Settings(BaseSettings):

    model_config = SettingsConfigDict(env_prefix="DEXTER_", extra="ignore")

    server_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    takeover_s: float = Field(default=1.0, gt=0)
    local_server_from: str | None = None
    local_start_s: float = Field(default=1800.0, gt=0)

    @field_validator("server_url", "api_key", "model", "local_server_from")
    @classmethod
    def read_empty_as_none(cls, value: str | None) -> str | None:
        return value or None


class SavedSetup:
    def __init__(self, folder: Path) -> None:
        self.path = folder / SETUP_FILE
        self.key = Credential(API_KEY_ACCOUNT)

    def read(self) -> dict:
        try:
            fields = json.loads(self.path.read_text())
        except ValueError as error:
            raise ValueError(f"The saved setup in {self.path} is broken: {error!r}.") from error
        if not isinstance(fields, dict):
            raise ValueError(f"The saved setup in {self.path} is broken: {fields!r}.")
        return fields

    def load(self) -> ServerAddress | None:
        if not self.path.exists():
            return None
        fields = self.read()
        try:
            return ServerAddress(fields["url"], self.key.get(), fields.get(MODEL))
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise ValueError(f"The saved setup in {self.path} is broken: {error!r}.") from error

    def runs_here(self) -> bool:
        if not self.path.exists():
            return False
        return self.read().get(RUNS_HERE) is True

    def local_device(self) -> str | None:
        device = self.read().get(LOCAL_DEVICE)
        if device == "xpu:0":  # Initial experimental setup stored a device index.
            return INTEL_GPU
        if device is not None and device != INTEL_GPU:
            raise ValueError(f"Unknown local device in {self.path}. Run setup again.")
        return device

    def save(self, address: ServerAddress, *, runs_here: bool = False, local_device: str | None = None) -> None:
        if address.key is None:
            self.key.delete()
        else:
            self.key.set(address.key)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fields: dict = {"url": address.url}
        if address.model is not None:
            fields[MODEL] = address.model
        if runs_here:
            fields[RUNS_HERE] = True
            if local_device is not None:
                fields[LOCAL_DEVICE] = local_device
        self.path.write_text(json.dumps(fields))
