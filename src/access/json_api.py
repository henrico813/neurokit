"""Sends the Discord and Matrix adapters' requests and reads the answers.

Each adapter builds one JsonApi with its chat app's URL, token and
error-body reader. Every failure becomes ChatAppNoAnswer, whose message
names the chat app and never holds the token.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.client import HTTPException
from typing import Any

from neurokit.access.adapter import ChatAppNoAnswer

_SCHEMES = ("http", "https")
# A token is printable ASCII with no space. http.client's error for any
# other header value repeats the header, token and all.
_TOKEN = re.compile(r"[!-~]+")
_TOO_MANY_REQUESTS = 429


class JsonApi:
    """Sends requests to one chat app's web API and decodes its answers."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        auth_scheme: str,
        label: str,
        read_error_body: Callable[
            [dict[str, Any]], tuple[str | None, float | None]
        ],
        headers: dict[str, str] | None = None,
    ) -> None:
        """Keeps where each request goes and how to read a failed answer.

        Spaces and line breaks around the token, as a token file may end,
        are dropped.

        Args:
            base_url: The API root that each request's path follows.
            token: The token for the Authorization header.
            auth_scheme: The word before the token, such as Bot or Bearer.
            label: The chat app as messages name it, such as Discord.
            read_error_body: Returns the reason and the asked wait in
                seconds from an error answer's JSON object. Either may be
                None, and the wait counts only for a 429 answer.
            headers: Other headers for each request, such as a User-Agent.
        """
        self._base_url = base_url
        self._token = token.strip()
        self._auth_scheme = auth_scheme
        self._label = label
        self._read_error_body = read_error_body
        self._headers = headers or {}

    def send(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        none_when_missing: bool = False,
    ) -> Any:
        """Sends one request and returns the chat app's JSON answer.

        Args:
            method: The HTTP method, such as GET.
            path: The path under the API root, with its query.
            body: The JSON body to send, or None for none.
            none_when_missing: True to return None for a 404 answer, as
                for a Matrix state event the room does not have.

        Returns:
            The decoded JSON, or None for a 404 when none_when_missing.

        Raises:
            ChatAppNoAnswer: When the chat app refuses, fails, asks to
                wait or gives no answer, or when the token or the URL
                cannot be used.
        """
        if not _TOKEN.fullmatch(self._token):
            raise ChatAppNoAnswer(
                f"the token for {self._label} is empty or holds a space, "
                "a line break or a character outside ASCII"
            )
        # urllib's error for another scheme repeats the URL, which may
        # hold a pasted token.
        if urllib.parse.urlsplit(self._base_url).scheme not in _SCHEMES:
            raise ChatAppNoAnswer(
                f"the URL for {self._label} is not an http or https URL"
            )
        headers = {
            **self._headers,
            "Authorization": f"{self._auth_scheme} {self._token}",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self._base_url + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as error:
            if error.code == 404 and none_when_missing:
                return None
            message, wait = self._read_failed_answer(error)
            raise ChatAppNoAnswer(message, wait) from error
        except (OSError, HTTPException, ValueError) as error:
            raise ChatAppNoAnswer(
                f"no answer from {self._label}: {error}"
            ) from error

    @contextmanager
    def expect_shape(self) -> Iterator[None]:
        """Raises ChatAppNoAnswer when an answer lacks a field or type.

        Yields:
            Nothing; the block reads fields from the chat app's answer.

        Raises:
            ChatAppNoAnswer: When the block raises KeyError, TypeError,
                ValueError or AttributeError, such as from ``.get`` on a
                list item that is not a JSON object.
        """
        try:
            yield
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise ChatAppNoAnswer(
                f"{self._label} answered in an unexpected shape: {error!r}"
            ) from error

    def _read_failed_answer(
        self, error: urllib.error.HTTPError
    ) -> tuple[str, float | None]:
        """Returns the message for an error answer, and any asked wait.

        A body that is not a JSON object counts as an empty one.

        Args:
            error: The chat app's answer with an error status.

        Returns:
            The message for ChatAppNoAnswer, and the wait in seconds or
            None.
        """
        try:
            body = json.load(error)
        except (OSError, ValueError):
            body = None
        if not isinstance(body, dict):
            body = {}
        reason, wait = self._read_error_body(body)
        if error.code != _TOO_MANY_REQUESTS:
            wait = None
        reason = reason or error.reason
        return f"{self._label} answered {error.code}: {reason}", wait
