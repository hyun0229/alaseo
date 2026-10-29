"""모델 공급자 플러그인. 진짜 서버 대신 가짜 HTTP(httpx2.MockTransport)로 요청 모양과 답 처리를 확인한다.

네트워크를 쓰지 않는다. 키도 임시 폴더의 가짜 키다.
"""

import json

import pytest

from alaseo.core.config import load_config
from alaseo.core.errors import ProviderError
from alaseo.spec import PluginContext

httpx2 = pytest.importorskip("httpx2")
pytest.importorskip("anthropic")
pytest.importorskip("openai")

from alaseo.plugins.anthropic_provider import AnthropicProvider  # noqa: E402
from alaseo.plugins.openai_provider import OpenAICompatProvider  # noqa: E402

FAKE_KEY = "test-key-not-real"
SCHEMA = {
    "type": "object",
    "properties": {"destination": {"type": "string", "enum": ["학원", "일정"]}},
    "required": ["destination"],
    "additionalProperties": False,
}


@pytest.fixture
def ctx(config_path, isolated_home):
    (isolated_home / "secrets").mkdir()
    (isolated_home / "secrets" / "anthropic").write_text(FAKE_KEY)
    return PluginContext(config=load_config(config_path))


def _mock(handler) -> "httpx2.Client":
    return httpx2.Client(transport=httpx2.MockTransport(handler))


def _anthropic_message(text: str, stop_reason: str = "end_turn") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        # 생각 블록이 앞에 와도 글 블록을 찾아야 한다
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": text},
        ],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 321,
            "output_tokens": 45,
            "cache_read_input_tokens": 2900,
            "cache_creation_input_tokens": 0,
        },
    }


def test_anthropic_request_and_parsing(ctx):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization", "") + request.headers.get(
            "x-api-key", ""
        )
        seen["body"] = json.loads(request.content)
        return httpx2.Response(200, json=_anthropic_message('{"destination": "일정"}'))

    provider = AnthropicProvider(http_client=_mock(handler))
    result = provider.complete_json(system="시스템", user="자료", schema=SCHEMA, ctx=ctx)

    assert result.data == {"destination": "일정"}
    assert (result.usage.input_tokens, result.usage.output_tokens) == (321, 45)
    assert result.usage.cache_read_input_tokens == 2900
    assert result.model == "claude-haiku-5-5"

    body = seen["body"]
    assert seen["url"].endswith("/v1/messages")
    assert FAKE_KEY in seen["auth"]  # 키는 파일에서 읽어 인증 헤더로만 간다
    assert body["model"] == "claude-haiku-5-5"
    # 시스템 프롬프트는 자료마다 같으므로 캐시 표시를 붙인다
    assert body["system"] == [
        {"type": "text", "text": "시스템", "cache_control": {"type": "ephemeral"}}
    ]
    assert body["messages"] == [{"role": "user", "content": "자료"}]
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
    assert body["output_config"]["effort"] == "low"
    assert "temperature" not in body  # Haiku 5.5는 sampling 값을 받지 않는다


@pytest.mark.parametrize(
    ("status", "payload", "message"),
    [
        (
            401,
            {"type": "error", "error": {"type": "authentication_error", "message": "bad"}},
            "거부",
        ),
        (404, {"type": "error", "error": {"type": "not_found_error", "message": "no"}}, "모델"),
        (400, {"type": "error", "error": {"type": "invalid_request_error", "message": "x"}}, "400"),
    ],
)
def test_anthropic_errors_become_provider_errors(ctx, status, payload, message):
    provider = AnthropicProvider(
        http_client=_mock(lambda request: httpx2.Response(status, json=payload))
    )
    with pytest.raises(ProviderError, match=message) as exc:
        provider.complete_json(system="s", user="u", schema=SCHEMA, ctx=ctx)
    assert FAKE_KEY not in str(exc.value)


@pytest.mark.parametrize(("stop", "message"), [("max_tokens", "잘렸습니다"), ("refusal", "거절")])
def test_anthropic_bad_stop_reasons(ctx, stop, message):
    reply = _anthropic_message('{"destination": "일', stop_reason=stop)
    provider = AnthropicProvider(http_client=_mock(lambda r: httpx2.Response(200, json=reply)))
    with pytest.raises(ProviderError, match=message):
        provider.complete_json(system="s", user="u", schema=SCHEMA, ctx=ctx)


def test_openai_compat_request_and_parsing(ctx):
    ctx.config.llm.provider = "openai-compat"
    ctx.config.llm.base_url = "http://localhost:11434/v1"  # Ollama
    ctx.config.llm.key_name = None  # 키 없이
    ctx.config.llm.model = "small-model"
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx2.Response(
            200,
            json={
                "id": "c1",
                "object": "chat.completion",
                "created": 0,
                "model": "small-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": '{"destination": "학원"}'},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57},
            },
        )

    provider = OpenAICompatProvider(http_client=_mock(handler))
    assert provider.unavailable_reason(ctx) is None  # 키가 필요 없다
    result = provider.complete_json(system="시스템", user="자료", schema=SCHEMA, ctx=ctx)

    assert result.data == {"destination": "학원"}
    assert (result.usage.input_tokens, result.usage.output_tokens) == (50, 7)
    assert seen["url"] == "http://localhost:11434/v1/chat/completions"
    body = seen["body"]
    assert body["messages"][0] == {"role": "system", "content": "시스템"}
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert body["max_tokens"] == ctx.config.llm.max_output_tokens


def test_openai_compat_non_json_answer(ctx):
    ctx.config.llm.base_url = "http://localhost:11434/v1"
    ctx.config.llm.key_name = None
    reply = {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "학원"},
                "finish_reason": "stop",
            }
        ],
    }
    provider = OpenAICompatProvider(http_client=_mock(lambda r: httpx2.Response(200, json=reply)))
    with pytest.raises(ProviderError, match="JSON"):
        provider.complete_json(system="s", user="u", schema=SCHEMA, ctx=ctx)


def test_openai_compat_needs_key_when_named(ctx):
    ctx.config.llm.key_name = "openai"
    assert "secret set openai" in OpenAICompatProvider().unavailable_reason(ctx)
