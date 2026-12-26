"""SharePoint and OneDrive, through Microsoft Graph.

    jarvis-dedup run --input "onedrive://me/Documents/Contracts"
    jarvis-dedup run --input "sharepoint://contoso.sharepoint.com/sites/Legal"

Three things make this worth having rather than mounting the drive:

**It does not download what it does not need.** Graph reports a hash for
every file - ``quickXorHash`` on OneDrive for Business and SharePoint,
``sha1Hash`` or ``sha256Hash`` on consumer OneDrive. Byte-identical
detection needs only that, so the single largest class of duplicate in a
corporate tenant is found for the cost of listing. Only files that survive
that pass are downloaded for text extraction. On a tenant of any size this
is the difference between a feasible scan and an egress bill.

**It asks what changed.** Graph delta queries return a token; the next run
passes it back and receives only what moved. A weekly re-scan of a static
tenant transfers almost nothing.

**It stores no secret.** Authentication is device-code by default: the user
signs in at microsoft.com with a code, and MSAL holds the token in memory
for the process. This project writes no credential anywhere. A caller who
wants unattended operation passes their own token provider, and owns that
decision explicitly.

Scopes needed, read-only: ``Files.Read.All`` and, for SharePoint document
libraries, ``Sites.Read.All``.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import IO, Any
from urllib.parse import quote

from .base import Source, SourceItem

GRAPH = "https://graph.microsoft.com/v1.0"
#: Microsoft's own public client id for device-code flows in dev tooling.
#: Override with your tenant's app registration for anything real.
DEFAULT_CLIENT_ID = "14d82eec-204b-4c2f-b7e8-296a70dab67e"
DEFAULT_SCOPES = ("Files.Read.All", "Sites.Read.All")

#: Graph hash fields, best first. quickXorHash is the only one OneDrive for
#: Business and SharePoint populate; the SHA fields are consumer-only.
_HASH_FIELDS = (("sha256Hash", "sha256"), ("sha1Hash", "sha1"),
                ("quickXorHash", "quickxor"))


class GraphAuthError(RuntimeError):
    """Sign-in did not complete."""


def device_code_token(
    client_id: str = DEFAULT_CLIENT_ID,
    tenant: str = "common",
    scopes: tuple[str, ...] = DEFAULT_SCOPES,
) -> Callable[[], str]:
    """A token provider that signs the user in at the console.

    Returns a callable so the token can be refreshed silently when it
    expires mid-scan - a tenant scan can easily outlive one.
    """
    try:
        import msal
    except ImportError as exc:  # pragma: no cover - import guard
        raise ImportError(
            "SharePoint and OneDrive need msal.\n"
            "  pip install 'jarvis-dedup[sharepoint]'"
        ) from exc

    app = msal.PublicClientApplication(
        client_id, authority=f"https://login.microsoftonline.com/{tenant}"
    )

    def token() -> str:
        accounts = app.get_accounts()
        result = app.acquire_token_silent(list(scopes), account=accounts[0]) \
            if accounts else None
        if not result:
            flow = app.initiate_device_flow(scopes=list(scopes))
            if "user_code" not in flow:
                raise GraphAuthError(f"could not start device flow: {flow}")
            print(flow["message"], flush=True)
            result = app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise GraphAuthError(
                result.get("error_description") or str(result)
            )
        return str(result["access_token"])

    return token


class GraphSource(Source):
    """A OneDrive folder or SharePoint document library."""

    scheme = "graph"

    def __init__(
        self,
        uri: str,
        *,
        token_provider: Callable[[], str] | None = None,
        session: Any = None,
        page_size: int = 200,
    ) -> None:
        self.uri = uri
        self.scheme, _, rest = uri.partition("://")
        self._target = rest.strip("/")
        self._token_provider = token_provider or device_code_token()
        self._page_size = page_size
        if session is None:
            import requests

            session = requests.Session()
        self._session = session
        self._drive_root: str | None = None

    # -- HTTP -------------------------------------------------------------
    def _get(self, url: str, **kwargs: Any) -> Any:
        """One Graph call, honouring 429/503 Retry-After.

        Graph throttles aggressively and tells you exactly how long to wait.
        Ignoring that header is how a tenant scan gets an application
        blocked, so the wait is taken literally rather than guessed at.
        """
        for attempt in range(6):
            response = self._session.get(
                url if url.startswith("http") else f"{GRAPH}/{url.lstrip('/')}",
                headers={"Authorization": f"Bearer {self._token_provider()}"},
                timeout=60,
                **kwargs,
            )
            if response.status_code in (429, 503, 504):
                delay = float(response.headers.get("Retry-After", 2 ** attempt))
                time.sleep(min(delay, 120))
                continue
            if response.status_code == 401 and attempt == 0:
                continue  # token just expired; the provider will refresh it
            response.raise_for_status()
            return response.json() if response.content else {}
        raise RuntimeError(f"Graph kept throttling {url}; giving up")

    # -- addressing -------------------------------------------------------
    def _root(self) -> str:
        """Resolve the URI to a Graph drive-item path, once."""
        if self._drive_root is not None:
            return self._drive_root

        if self.scheme == "onedrive":
            owner, _, folder = self._target.partition("/")
            base = "me/drive" if owner in ("me", "") else f"users/{owner}/drive"
            self._drive_root = (
                f"{base}/root:/{quote(folder)}:" if folder else f"{base}/root"
            )
        elif self.scheme == "sharepoint":
            host, _, rest = self._target.partition("/")
            site_path, _, folder = rest.partition("::")
            site = self._get(f"sites/{host}:/{site_path}")["id"]
            self._drive_root = (
                f"sites/{site}/drive/root:/{quote(folder)}:"
                if folder else f"sites/{site}/drive/root"
            )
        else:
            raise ValueError(f"not a Graph URI: {self.uri}")
        return self._drive_root

    # -- Source -----------------------------------------------------------
    def list(self) -> Iterator[SourceItem]:
        yield from self._walk(self._root(), prefix="")

    def _walk(self, node: str, prefix: str) -> Iterator[SourceItem]:
        url: str | None = (
            f"{node}/children?$top={self._page_size}"
            f"&$select=id,name,size,file,folder,eTag,lastModifiedDateTime"
        )
        children: list[dict] = []
        while url:
            page = self._get(url)
            children.extend(page.get("value", []))
            url = page.get("@odata.nextLink")

        # Sorted for the same reason every other source sorts: two runs over
        # an unchanged tree must produce the same order.
        for child in sorted(children, key=lambda c: c.get("name", "")):
            name = child.get("name", "")
            key = f"{prefix}{name}"
            if "folder" in child:
                base = self._root()
                sub = f"{base.rstrip(':')}/{quote(key)}:" if base.endswith(":") \
                    else f"{base}:/{quote(key)}:"
                yield from self._walk(sub, prefix=f"{key}/")
            elif "file" in child:
                yield SourceItem(
                    key=key,
                    name=name,
                    size=int(child.get("size") or 0),
                    version=str(child.get("eTag")
                               or child.get("lastModifiedDateTime") or ""),
                    content_hash=_hash_of(child),
                    extra={"id": child["id"], "uri": f"{self.uri}/{key}"},
                )

    def open(self, item: SourceItem) -> IO[bytes]:
        import io

        return io.BytesIO(self.read(item))

    def read(self, item: SourceItem) -> bytes:
        response = self._session.get(
            f"{GRAPH}/me/drive/items/{item.extra['id']}/content"
            if self.scheme == "onedrive"
            else f"{GRAPH}/drives/items/{item.extra['id']}/content",
            headers={"Authorization": f"Bearer {self._token_provider()}"},
            timeout=300,
        )
        response.raise_for_status()
        return bytes(response.content)

    def delta(self, since: str | None = None) -> tuple[Iterator[SourceItem], str]:
        """Only what changed, using Graph's own delta token."""
        url = since or f"{self._root()}/delta"
        items: list[SourceItem] = []
        token = ""
        while url:
            page = self._get(url)
            for child in page.get("value", []):
                if "file" not in child or child.get("deleted"):
                    continue
                items.append(SourceItem(
                    key=child.get("name", ""),
                    name=child.get("name", ""),
                    size=int(child.get("size") or 0),
                    version=str(child.get("eTag") or ""),
                    content_hash=_hash_of(child),
                    extra={"id": child["id"]},
                ))
            token = page.get("@odata.deltaLink", "") or token
            url = page.get("@odata.nextLink")
        return iter(items), token

    def close(self) -> None:
        closer = getattr(self._session, "close", None)
        if callable(closer):
            closer()

    def __repr__(self) -> str:
        return f"GraphSource({self.uri!r})"


def _hash_of(item: dict) -> str:
    """Graph's own content hash, normalised to ``algorithm:value``.

    Only comparable between two items reporting the *same* algorithm, which
    is why the algorithm travels with the value instead of being assumed.
    """
    hashes = (item.get("file") or {}).get("hashes") or {}
    for field, label in _HASH_FIELDS:
        value = hashes.get(field)
        if value:
            return f"{label}:{str(value).lower()}"
    return ""
