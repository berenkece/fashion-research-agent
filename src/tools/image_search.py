"""Image search (D2): Serper (Google Images). Workflow code depends only on `ImageSearchProvider`.

Only URLs are kept (D9): the image URL and the page it was found on. Nothing is downloaded.
"""

from typing import Any, Protocol

from pydantic import BaseModel

from src.config import serper_api_key


class ImageResult(BaseModel):
    image_url: str
    source_url: str  # the page the image appears on (what D9 verifies)
    title: str = ""  # that page's title
    source: str = ""  # site name as the provider gives it
    width: int | None = None
    height: int | None = None
    provider: str = ""


class ImageSearchError(RuntimeError):
    """An image search call failed (network, auth, quota, bad response)."""


class ImageSearchProvider(Protocol):
    name: str

    def search(self, query: str, max_results: int = 10) -> list[ImageResult]: ...


SERPER_IMAGES_URL = "https://google.serper.dev/images"


class SerperImageProvider:
    """Serper images API: POST /images with an X-API-KEY header."""

    name = "serper"

    def __init__(self, api_key: str | None = None, client: Any | None = None, timeout: float = 30.0) -> None:
        self._api_key = api_key
        self._client = client
        self._timeout = timeout

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx2

            self._client = httpx2.Client(timeout=self._timeout)
        return self._client

    def search(self, query: str, max_results: int = 10) -> list[ImageResult]:
        import httpx2

        api_key = self._api_key or serper_api_key()
        try:
            response = self._get_client().post(
                SERPER_IMAGES_URL, json={"q": query, "num": max_results},
                headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            )
            response.raise_for_status()
            payload = response.json()
        except httpx2.HTTPStatusError as exc:
            raise ImageSearchError(f"serper: HTTP {exc.response.status_code}") from exc
        except (httpx2.HTTPError, ValueError) as exc:
            raise ImageSearchError(f"serper: {type(exc).__name__}: {exc}") from exc

        results = []
        for item in payload.get("images") or []:
            image_url = (item.get("imageUrl") or "").strip()
            source_url = (item.get("link") or "").strip()
            if not image_url or not source_url:
                continue
            results.append(ImageResult(
                image_url=image_url, source_url=source_url, title=(item.get("title") or "").strip(),
                source=(item.get("source") or "").strip(), width=_int(item.get("imageWidth")),
                height=_int(item.get("imageHeight")), provider=self.name,
            ))
        return results[:max_results]


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def make_image_provider() -> ImageSearchProvider:
    """Serper from SERPER_API_KEY. Raises ConfigError if the key is missing (D2: search disabled)."""
    return SerperImageProvider(api_key=serper_api_key())
