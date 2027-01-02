"""One call to a model. Everything else here keeps a call from being a surprise: its price, its tools, its errors."""

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pitwall.budget import Usage, price_of

Json = dict[str, Any]
CALL_SECONDS = 180  # less than a turn, so one silent call does not use all of it
MAX_BODY = 380_000  # bytes. Squid refuses a request over 400 KB


UNSENDABLE = "the conversation has text that cannot be sent"


class LLMError(RuntimeError):
    """The call gave no reply. `billed` is False only when the API refused the request before it did any work."""

    def __init__(self, text: str, billed: bool = True, ours: bool = True) -> None:
        super().__init__(text)
        self.billed, self.ours = billed, ours  # not ours: the model itself wrote what cannot be sent


@dataclass(frozen=True)
class Reply:
    content: list[Json]  # the blocks as they came. They go back unchanged, because the API checks the history
    stop_reason: str
    usage: Usage = field(default_factory=Usage)


class LLM(Protocol):
    model: str

    def complete(self, system: str, messages: list[Json], tools: list[Json], max_tokens: int) -> Reply: ...


def check_tools(tools: list[Json], server_tools: frozenset[str] = frozenset()) -> None:
    """A tool with a `type` runs on Anthropic's servers, and can contact other sites. Ours have a schema instead."""
    for tool in tools:
        if "input_schema" not in tool or tool.get("type", "custom") != "custom":
            name = str(tool.get("type"))
            if name not in server_tools:
                raise ValueError(f"the tool `{name}` runs on the provider's servers, and this run did not ask for it")


class AnthropicLLM:
    """Runs inside the agent's container. Squid, outside of it, adds the key."""

    def __init__(self, model: str, effort: str = "medium", server_tools: frozenset[str] = frozenset(), client: Any = None) -> None:
        import anthropic

        price_of(model)
        self.model, self._effort, self._server_tools, self._errors = model, effort, server_tools, anthropic
        # Each try can cost money, and only the first one is reserved.
        self._client = (client or anthropic.Anthropic()).with_options(max_retries=0, timeout=CALL_SECONDS)

    def complete(self, system: str, messages: list[Json], tools: list[Json], max_tokens: int) -> Reply:
        check_tools(tools, self._server_tools)
        try:
            message = self._client.messages.create(
                model=self.model,
                system=system,
                messages=messages,
                tools=tools,
                max_tokens=max_tokens,
                cache_control={"type": "ephemeral"},
                output_config={"effort": self._effort},
                inference_geo="global",  # another place costs 10% more, and a workspace can have one as its default
            )
        # The text of an error can quote the request, so only its kind goes on.
        except self._errors.APIStatusError as error:
            kind = (error.body or {}).get("error", {}).get("type") if isinstance(error.body, dict) else None
            word = f" ({kind})" if isinstance(kind, str) and re.fullmatch("[a-z_]{1,40}", kind) else ""
            maybe_billed = error.status_code >= 500 or error.status_code in (408, 409)
            raise LLMError(f"the API answered {error.status_code}{word}", billed=maybe_billed) from None
        except self._errors.APIError as error:
            raise LLMError(f"no answer from the API: {type(error).__name__}") from None
        except UnicodeError:  # half a character, which the model can write in a tool call
            raise LLMError(UNSENDABLE, billed=False, ours=False) from None
        used = message.usage
        usage = Usage(used.input_tokens, used.cache_creation_input_tokens or 0, used.cache_read_input_tokens or 0, used.output_tokens)
        return Reply([block.to_dict() for block in message.content], message.stop_reason or "unknown", usage)


class RecordedLLM:
    """Gives the replies of a file, in order. Costs nothing."""

    def __init__(self, recording: Path, model: str = "claude-sonnet-5-6") -> None:
        self.model = model
        self._replies = [json.loads(line) for line in recording.read_text(encoding="utf-8").splitlines()]
        self.requests: list[Json] = []

    def complete(self, system: str, messages: list[Json], tools: list[Json], max_tokens: int) -> Reply:
        check_tools(tools)
        self.requests.append(json.loads(json.dumps({"system": system, "messages": messages, "tools": tools, "max_tokens": max_tokens})))
        if not self._replies:
            raise LLMError("the recording has no more replies", billed=False)
        reply = self._replies.pop(0)
        return Reply(reply["content"], reply["stop_reason"], Usage(**reply.get("usage", {})))


class Recorder:
    """Passes calls on, and writes each reply down for `RecordedLLM`."""

    def __init__(self, llm: LLM, recording: Path) -> None:
        self.model, self._llm, self._recording = llm.model, llm, recording

    def complete(self, system: str, messages: list[Json], tools: list[Json], max_tokens: int) -> Reply:
        reply = self._llm.complete(system, messages, tools, max_tokens)
        with self._recording.open("a", encoding="utf-8") as file:
            file.write(json.dumps(asdict(reply)) + "\n")
        return reply


PROVIDERS = {"anthropic": AnthropicLLM}


def choose(provider: str, model: str) -> LLM:
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider `{provider}`")
    return PROVIDERS[provider](model)
