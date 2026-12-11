"""Manual portal launcher. Automated password checks live in tests/."""
from types import SimpleNamespace

from mass_assistant.tools.auth_tool import AUTH_TOOL

if __name__ == "__main__":
    print("--- Testing AUTH_TOOL ---")
    runtime = SimpleNamespace(config={"configurable": {"thread_id": "manual-auth-check"}})
    result = AUTH_TOOL.func(runtime=runtime)
    print(result)
