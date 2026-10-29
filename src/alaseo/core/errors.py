"""사용자에게 보여 줄 오류.

AlaseoError는 "사용자가 고칠 수 있는 문제"다. CLI는 이것을 잡아 traceback 없이 한국어 메시지만 보여 준다.
그 밖의 예외는 프로그램 버그이므로 그대로 터지게 둔다.
"""


class AlaseoError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 오류."""


class ConfigError(AlaseoError):
    """설정 파일이 없거나 잘못됨."""


class PluginNotFoundError(AlaseoError):
    """설정에서 고른 플러그인이 설치돼 있지 않음."""


class ItemNotFoundError(AlaseoError):
    """해당 id의 자료가 없음."""


class SecretMissingError(AlaseoError):
    """설정에 적힌 이름의 API 키 파일이 없음. 메시지에 키 값은 절대 넣지 않는다."""


class ProviderError(AlaseoError):
    """LLM 공급자 호출 실패 (네트워크, 인증, 거절, 잘린 답 ...). 자료는 inbox에 남는다."""
