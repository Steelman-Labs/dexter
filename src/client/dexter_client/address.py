from dataclasses import dataclass
from urllib.parse import urlsplit

from vla_client.session import EndpointSource, FixedEndpoint, HostedApi, HostedApiEndpoint

SELF_HOSTED_SCHEMES = ("ws://", "wss://")
API_SCHEME = "https://"


@dataclass(frozen=True)
class ServerAddress:

    url: str
    key: str | None
    model: str | None = None

    def __post_init__(self) -> None:
        if not self.url.startswith((*SELF_HOSTED_SCHEMES, API_SCHEME)):
            raise ValueError(
                f"The server URL must start with ws://, wss:// or https://, got {self.url!r}. "
                "Use ws:// or wss:// for your own server and https:// for the hosted API."
            )
        if not urlsplit(self.url).hostname:
            raise ValueError(f"The server URL {self.url!r} names no host.")
        if self.hosted and not self.key:
            raise ValueError("A server URL that starts with https:// needs a key. Set DEXTER_API_KEY.")
        if self.model is not None and not self.hosted:
            raise ValueError(
                f"A model is set, and the server URL {self.url!r} is your own server. "
                "Only the hosted API takes a model. Unset DEXTER_MODEL or use an https:// server URL."
            )

    @property
    def hosted(self) -> bool:
        return self.url.startswith(API_SCHEME)

    def endpoint(self, api: HostedApi | None) -> EndpointSource:
        if not self.hosted:
            return FixedEndpoint(self.url, self.key or None)
        if api is None:
            raise ValueError("A hosted address needs an API client")
        return HostedApiEndpoint(api, self.model)
