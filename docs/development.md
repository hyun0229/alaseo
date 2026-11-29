# 개발

[← README](../README.md)

```bash
uv run pytest
uv run ruff check
uv run ruff format
```

테스트는 임시 폴더만 쓴다. 진짜 `~/.config`나 `~/alaseo-vault`를 건드리지 않는다. LLM과 텔레그램 Bot API는 가짜 공급자와 가짜 HTTP(httpx2.MockTransport)로, 디스코드는 가짜 메시지·상호작용 객체로 확인하고, 네트워크나 진짜 키를 쓰지 않는다.
