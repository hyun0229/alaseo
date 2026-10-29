"""Anthropic(Claude) 모델 공급자. 공식 `anthropic` SDK를 쓴다.

설치: `uv sync --extra anthropic` (또는 `pip install 'alaseo[anthropic]'`)

- 자료 하나마다 messages.create를 한 번 부른다. 대화를 이어 가지 않는다(세션 없음).
- 구조화된 출력(output_config.format = json_schema)으로 답의 형식을 강제한다.
  모델이 설명 문장을 덧붙이거나 JSON을 깨뜨리지 못하고, enum 밖의 목적지를 고르지 못한다.
- effort(생각 깊이)는 설정의 llm.effort. 분류처럼 단순한 일은 low가 싸고 빠르다.
- 시스템 프롬프트(목적지 설명 + 규칙 + 용어집, 수천 토큰)는 자료마다 똑같으므로 프롬프트 캐시를 켠다
  (cache_control). 5분 안에 다시 부르면 그 부분은 약 0.1배 가격이다. 가져오기처럼 연달아 부를 때 크게 싸진다.
  캐시가 안 맞으면(첫 호출 등) 그 부분은 약 1.25배로 한 번 쓴다.
- 키는 설정의 key_name으로 파일에서 실행 중에 읽어 SDK에 바로 넘긴다. 어디에도 적지 않는다.
  key_name을 비우면 SDK 기본 방식(ANTHROPIC_API_KEY 환경변수 등)을 쓴다.
"""

import importlib.util
import json
from typing import Any

from alaseo.core.errors import ProviderError
from alaseo.spec import Completion, PluginContext, Usage

INSTALL_HINT = "설치: uv sync --extra anthropic  (또는 pip install 'alaseo[anthropic]')"


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, http_client: Any = None):
        # 테스트에서 가짜 HTTP 클라이언트(httpx2.MockTransport)를 넣으려고 둔다. 평소엔 None.
        self.http_client = http_client

    def unavailable_reason(self, ctx: PluginContext) -> str | None:
        if importlib.util.find_spec("anthropic") is None:
            return f"anthropic 패키지가 없습니다. {INSTALL_HINT}"
        key_name = ctx.config.llm.key_name
        if key_name and not ctx.has_secret(key_name):
            return f"API 키 '{key_name}'가 없습니다. SSH에서 `secret set {key_name}`으로 넣으세요"
        return None

    def _client(self, ctx: PluginContext) -> Any:
        try:
            import anthropic
        except ImportError as exc:
            raise ProviderError(f"anthropic 패키지가 없습니다. {INSTALL_HINT}") from exc
        llm = ctx.config.llm
        api_key = ctx.read_secret(llm.key_name) if llm.key_name else None
        return anthropic.Anthropic(
            api_key=api_key,
            base_url=llm.base_url,
            timeout=llm.timeout_seconds,
            max_retries=2,  # 429·5xx·연결 오류는 SDK가 알아서 두 번까지 다시 시도한다
            http_client=self.http_client,
        )

    def complete_json(
        self, *, system: str, user: str, schema: dict[str, Any], ctx: PluginContext
    ) -> Completion:
        import anthropic

        llm = ctx.config.llm
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
        if llm.effort:
            output_config["effort"] = llm.effort
        try:
            response = self._client(ctx).messages.create(
                model=llm.model,
                max_tokens=llm.max_output_tokens,
                # 바뀌지 않는 시스템 프롬프트 끝에 캐시 표시. 바뀌는 자료(user)는 그 뒤에 온다.
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": user}],
                output_config=output_config,
            )
        # 구체적인 오류부터 잡는다. 메시지에는 키 값이 들어가지 않는다.
        except anthropic.AuthenticationError as exc:
            raise ProviderError(
                f"API 키가 거부됐습니다 (키 이름: {llm.key_name}). `secret test {llm.key_name}`로 확인하세요."
            ) from exc
        except anthropic.NotFoundError as exc:
            raise ProviderError(
                f"모델 '{llm.model}'을 찾을 수 없습니다. 설정 llm.model을 확인하세요."
            ) from exc
        except anthropic.RateLimitError as exc:
            raise ProviderError("요청 한도를 넘었습니다. 잠시 뒤 다시 해 보세요.") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"Anthropic API 오류 {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError("Anthropic API에 연결하지 못했습니다 (네트워크 확인).") from exc

        if response.stop_reason == "refusal":
            raise ProviderError("모델이 이 자료의 판단을 거절했습니다.")
        if response.stop_reason == "max_tokens":
            raise ProviderError("답이 중간에 잘렸습니다. 설정 llm.max_output_tokens를 늘려 보세요.")
        # 생각(thinking) 블록이 앞에 올 수 있으니 순서가 아니라 type으로 글 블록을 찾는다
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise ProviderError("모델의 답에 글이 없습니다.")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProviderError("모델의 답이 JSON이 아닙니다.") from exc
        return Completion(
            data=data,
            usage=Usage(
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cache_read_input_tokens=response.usage.cache_read_input_tokens or 0,
                cache_creation_input_tokens=response.usage.cache_creation_input_tokens or 0,
            ),
            model=response.model,
        )
