"""OpenAI 호환 모델 공급자. 공식 `openai` SDK를 base_url과 함께 쓴다.

설치: `uv sync --extra openai` (또는 `pip install 'alaseo[openai]'`)

"OpenAI 호환"은 OpenAI와 같은 모양의 API(/v1/chat/completions)를 말한다. 주소만 바꾸면
OpenAI, Ollama(내 컴퓨터), Gemini, OpenRouter 등을 같은 코드로 부를 수 있다.

    llm:
      provider: openai-compat
      model: qwen3:8b
      base_url: http://localhost:11434/v1   # Ollama
      key_name:                             # Ollama는 키가 필요 없다

구조화된 출력은 response_format = json_schema(strict)로 요청한다. 이걸 지원하지 않는
서버·모델도 있으니, 답이 형식에 맞지 않으면 ProviderError가 나고 자료는 inbox에 남는다.
"""

import importlib.util
import json
from typing import Any

from alaseo.core.errors import ProviderError
from alaseo.spec import Completion, PluginContext, Usage

INSTALL_HINT = "설치: uv sync --extra openai  (또는 pip install 'alaseo[openai]')"


class OpenAICompatProvider:
    name = "openai-compat"

    def __init__(self, http_client: Any = None):
        self.http_client = http_client  # 테스트용 가짜 HTTP 클라이언트. 평소엔 None

    def unavailable_reason(self, ctx: PluginContext) -> str | None:
        if importlib.util.find_spec("openai") is None:
            return f"openai 패키지가 없습니다. {INSTALL_HINT}"
        key_name = ctx.config.llm.key_name
        if key_name and not ctx.has_secret(key_name):
            return f"API 키 '{key_name}'가 없습니다. SSH에서 `secret set {key_name}`으로 넣으세요"
        return None

    def _client(self, ctx: PluginContext) -> Any:
        try:
            import openai
        except ImportError as exc:
            raise ProviderError(f"openai 패키지가 없습니다. {INSTALL_HINT}") from exc
        llm = ctx.config.llm
        # 키가 필요 없는 서버(Ollama)도 SDK는 빈 값이 아닌 키를 요구해서 아무 글자나 넣는다
        api_key = ctx.read_secret(llm.key_name) if llm.key_name else "no-key"
        return openai.OpenAI(
            api_key=api_key,
            base_url=llm.base_url,
            timeout=llm.timeout_seconds,
            max_retries=2,
            http_client=self.http_client,
        )

    def complete_json(
        self, *, system: str, user: str, schema: dict[str, Any], ctx: PluginContext
    ) -> Completion:
        import openai

        llm = ctx.config.llm
        # 진짜 OpenAI는 max_completion_tokens를, 다른 호환 서버(Ollama 등)는 대개 max_tokens를 받는다
        limit = "max_completion_tokens" if llm.base_url is None else "max_tokens"
        try:
            response = self._client(ctx).chat.completions.create(
                model=llm.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": "classification", "schema": schema, "strict": True},
                },
                **{limit: llm.max_output_tokens},
            )
        except openai.AuthenticationError as exc:
            raise ProviderError(f"API 키가 거부됐습니다 (키 이름: {llm.key_name}).") from exc
        except openai.NotFoundError as exc:
            raise ProviderError(
                f"모델 '{llm.model}'을 찾을 수 없습니다 (주소: {llm.base_url})."
            ) from exc
        except openai.RateLimitError as exc:
            raise ProviderError("요청 한도를 넘었습니다. 잠시 뒤 다시 해 보세요.") from exc
        except openai.APIStatusError as exc:
            raise ProviderError(f"API 오류 {exc.status_code}: {exc.message}") from exc
        except openai.APIConnectionError as exc:
            raise ProviderError(f"{llm.base_url or 'OpenAI'}에 연결하지 못했습니다.") from exc

        if not response.choices:
            raise ProviderError("모델의 답이 비어 있습니다.")
        choice = response.choices[0]
        if getattr(choice.message, "refusal", None):
            raise ProviderError("모델이 이 자료의 판단을 거절했습니다.")
        if choice.finish_reason == "length":
            raise ProviderError("답이 중간에 잘렸습니다. 설정 llm.max_output_tokens를 늘려 보세요.")
        try:
            data = json.loads(choice.message.content or "")
        except json.JSONDecodeError as exc:
            raise ProviderError(
                "모델의 답이 JSON이 아닙니다 (구조화된 출력 미지원일 수 있음)."
            ) from exc
        usage = response.usage
        return Completion(
            data=data,
            usage=Usage(
                input_tokens=usage.prompt_tokens if usage else 0,
                output_tokens=usage.completion_tokens if usage else 0,
            ),
            model=response.model or llm.model,
        )
