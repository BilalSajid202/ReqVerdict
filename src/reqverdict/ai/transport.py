"""The only code that opens a network connection, and only for one confirmed request (AI-05).

It uses the standard library rather than the provider SDKs on purpose. The user confirms the exact bytes, so there must be no
automatic retry, no redirect, no proxy or credential taken from the environment, and one small file to audit.
"""

from __future__ import annotations

import contextlib
import http.client
import socket
import ssl
import threading
import time

from ..core.admin import offline_locked
from ..core.errors import Incomplete, RVError
from .providers import HOSTS, Request, authentication

MAX_REPLY = 1024 * 1024


class Failure(Incomplete):
    """A request without a usable answer. `sent` is true when it may be charged."""

    def __init__(self, outcome: str, code: str, message: str, action: str, sent: bool):
        charge = " The provider may still charge for it." if sent else ""
        super().__init__(code, message + charge, action + " Your draft and evidence are unchanged.")
        self.outcome, self.sent = outcome, sent


def _connection(request: Request, timeout: float) -> http.client.HTTPConnection:
    if request.provider == "local":
        return http.client.HTTPConnection(request.host, request.port, timeout=timeout)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # Verifies the certificate and host name. Writes no key log.
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_default_certs()
    return http.client.HTTPSConnection(request.host, request.port, timeout=timeout, context=context)


def send(request: Request, key: str | None, timeout: float, cancel: threading.Event) -> tuple[int, bytes]:
    """Send once. Never called again for the same request."""
    if request.provider == "local":
        if request.host not in ("127.0.0.1", "::1"):
            raise Incomplete("DESTINATION_REFUSED", "A local model must use a loopback address.", "Configure the profile again.")
    elif offline_locked():
        raise Incomplete("OFFLINE_LOCKED", "The administrator has locked external requests on this computer.", "Continue without AI.")
    elif HOSTS.get(request.provider) != request.host:
        raise Incomplete("DESTINATION_REFUSED", "The destination does not belong to the provider.", "Configure the profile again.")
    header = authentication(request.provider, key)
    connection = _connection(request, timeout)
    state: dict = {"sent": False}
    done, stop, gate = threading.Event(), threading.Event(), threading.Lock()

    def work() -> None:
        try:
            connection.connect()
            with gate:
                if stop.is_set():
                    return
                state["sent"] = True
            connection.request(request.method, request.path, body=request.body or None, headers=dict([*request.headers, *([header] if header else [])]))
            response = connection.getresponse()
            state["result"] = (response.status, response.read(MAX_REPLY + 1))
        except Exception as exc:
            state["error"] = exc
        finally:
            done.set()

    threading.Thread(target=work, daemon=True).start()
    deadline = time.monotonic() + timeout
    while not done.wait(0.05) and not cancel.is_set() and time.monotonic() < deadline:
        pass
    with gate:  # After this point the worker either has sent the request or never will.
        stop.set()
        sent = state["sent"]
    finished = done.is_set()
    with contextlib.suppress(OSError, AttributeError):
        connection.sock.shutdown(socket.SHUT_RDWR)
    if finished:
        connection.close()
    if not finished:
        if cancel.is_set():
            raise Failure("cancelled", "AI_CANCELLED", "The AI request was cancelled.", "Continue without AI.", sent)
        raise Failure("timeout", "AI_TIMEOUT", f"The provider did not answer within {timeout:g} seconds.", "Try again later yourself. Nothing is repeated automatically.", sent)
    if "result" not in state:
        error = state.get("error")
        if isinstance(error, RVError):
            raise error
        if isinstance(error, TimeoutError):
            raise Failure("timeout", "AI_TIMEOUT", f"The provider did not answer within {timeout:g} seconds.", "Try again later yourself. Nothing is repeated automatically.", sent)
        text = "The provider's certificate could not be verified." if isinstance(error, ssl.SSLCertVerificationError) else "The provider could not be reached."
        raise Failure("unreachable", "AI_UNREACHABLE", text, "Check the connection, or continue without AI.", sent)
    status, body = state["result"]
    if 300 <= status < 400:
        raise Failure("redirected", "AI_REDIRECTED", "The provider answered with a redirect, which is never followed.", "Check the profile.", sent)
    if status != 200:
        outcome, message, action = {
            400: ("rejected", "The provider rejected the request.", "Check that the model supports structured output, and check the effort setting."),
            401: ("denied", "The provider refused the key.", "Replace the key."), 403: ("denied", "The key has no access to this model.", "Check the account, or replace the key."),
            404: ("rejected", "The provider does not know this model.", "Check the model name."), 429: ("throttled", "The provider is limiting requests.", "Try again later yourself."),
        }.get(status, ("provider_error", f"The provider answered with status {status}.", "Try again later yourself."))
        raise Failure(outcome, "AI_" + outcome.upper(), message, action, sent)
    if len(body) > MAX_REPLY:
        raise Failure("malformed", "AI_MALFORMED", "The provider's answer is larger than 1 MiB.", "Continue without AI.", sent)
    return status, body
