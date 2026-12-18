from dexter_setup.credentials import Credential

TOKEN_ACCOUNT = "wayland-restore-token"


class KeyringTokenStore:
    def __init__(self, *, screencast: bool = False) -> None:
        self.credential = Credential("wayland-screencast-token" if screencast else TOKEN_ACCOUNT)

    def load(self) -> str | None:
        return self.credential.get()

    def replace(self, token: str) -> None:
        if not token:
            raise ValueError("A restore token cannot be empty. Call clear to forget the token.")
        self.credential.set(token)

    def clear(self) -> None:
        self.credential.delete()
