"""alaseo(알아서): 던지면 알아서 정리하는 개인 두 번째 뇌.

세 층으로 나뉜다.
- alaseo.core    : 본체. 자료 모델, 처리 흐름, 설정, 저장, 플러그인 찾기.
- alaseo.spec    : 플러그인이 지켜야 할 약속(Protocol). 플러그인은 이것만 보고 만든다.
- alaseo.plugins : 내장 플러그인. 남의 플러그인과 똑같이 entry point로 붙는다.
"""

__version__ = "0.1.0"
