"""Tests for brain.patterns.tools — ToolSpec and @tool decorator."""

from __future__ import annotations


from brain.patterns.tools import ToolSpec, tool, tools_to_dict, tools_to_openai_schemas


# ---------------------------------------------------------------------------
# ToolSpec direct construction
# ---------------------------------------------------------------------------


class TestToolSpec:
    def test_callable(self):
        spec = ToolSpec(
            name="greet",
            fn=lambda name: f"Hello, {name}!",
            description="Greet someone",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        )
        assert spec("Alice") == "Hello, Alice!"

    def test_to_openai_schema(self):
        spec = ToolSpec(
            name="search",
            fn=lambda q: f"[{q}]",
            description="Search the web",
            parameters={
                "type": "object",
                "properties": {"q": {"type": "string"}},
                "required": ["q"],
            },
        )
        schema = spec.to_openai_schema()
        assert schema["type"] == "function"
        assert schema["function"]["name"] == "search"
        assert schema["function"]["description"] == "Search the web"
        assert schema["function"]["parameters"]["required"] == ["q"]

    def test_to_anthropic_schema(self):
        spec = ToolSpec(
            name="lookup",
            fn=lambda k: k,
            description="Look up a key",
            parameters={
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
        )
        schema = spec.to_anthropic_schema()
        assert schema["name"] == "lookup"
        assert schema["description"] == "Look up a key"
        assert "input_schema" in schema
        assert schema["input_schema"]["required"] == ["key"]

    def test_to_dict(self):
        spec = ToolSpec(name="fn", fn=lambda: None, description="d", parameters={})
        d = spec.to_dict()
        assert d == {"name": "fn", "description": "d", "parameters": {}}

    def test_name_and_description_preserved(self):
        spec = ToolSpec(
            name="my_tool", fn=lambda: None, description="Does something", parameters={}
        )
        assert spec.name == "my_tool"
        assert spec.description == "Does something"


# ---------------------------------------------------------------------------
# @tool decorator
# ---------------------------------------------------------------------------


class TestToolDecorator:
    def test_basic_decoration(self):
        @tool("Search the web for information")
        def search(query: str) -> str:
            return f"[result: {query}]"

        assert isinstance(search, ToolSpec)
        assert search.name == "search"
        assert search.description == "Search the web for information"

    def test_callable_after_decoration(self):
        @tool("Echo a message")
        def echo(text: str) -> str:
            return text

        assert echo("hello") == "hello"

    def test_parameter_inference_from_type_hints(self):
        @tool("Compute the sum")
        def add(a: int, b: int) -> int:
            return a + b

        params = add.parameters
        assert params["type"] == "object"
        assert params["properties"]["a"]["type"] == "integer"
        assert params["properties"]["b"]["type"] == "integer"
        assert set(params["required"]) == {"a", "b"}

    def test_required_vs_optional_params(self):
        @tool("Fetch results")
        def fetch(query: str, top_k: int = 5) -> list:
            return []

        params = fetch.parameters
        assert "query" in params["required"]
        assert "top_k" not in params["required"]

    def test_custom_name_override(self):
        @tool("Do a thing", name="custom_name")
        def original_name(x: str) -> str:
            return x

        assert original_name.name == "custom_name"

    def test_custom_parameters_override(self):
        custom_params = {
            "type": "object",
            "properties": {"q": {"type": "string", "description": "Search query"}},
            "required": ["q"],
        }

        @tool("Search", parameters=custom_params)
        def search(q: str) -> str:
            return q

        assert search.parameters is custom_params
        assert search.parameters["properties"]["q"]["description"] == "Search query"

    def test_string_type_hint_default(self):
        @tool("No hints function")
        def no_hints(x, y):  # type: ignore[no-untyped-def]
            return x

        # Should still build parameters without crashing
        assert "properties" in no_hints.parameters

    def test_openai_schema_from_decorated(self):
        @tool("Fetch a webpage")
        def fetch_page(url: str) -> str:
            return f"[page: {url}]"

        schema = fetch_page.to_openai_schema()
        assert schema["function"]["name"] == "fetch_page"
        assert schema["function"]["parameters"]["properties"]["url"]["type"] == "string"

    def test_anthropic_schema_from_decorated(self):
        @tool("Translate text")
        def translate(text: str, target_lang: str) -> str:
            return text

        schema = translate.to_anthropic_schema()
        assert schema["name"] == "translate"
        assert "text" in schema["input_schema"]["properties"]


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------


class TestUtilityHelpers:
    def _make_specs(self):
        @tool("Search")
        def search(query: str) -> str:
            return f"[{query}]"

        @tool("Fetch")
        def fetch(url: str) -> str:
            return f"[{url}]"

        return [search, fetch]

    def test_tools_to_dict(self):
        specs = self._make_specs()
        d = tools_to_dict(specs)
        assert set(d.keys()) == {"search", "fetch"}
        assert callable(d["search"])
        assert d["search"]("q") == "[q]"

    def test_tools_to_openai_schemas(self):
        specs = self._make_specs()
        schemas = tools_to_openai_schemas(specs)
        assert len(schemas) == 2
        names = {s["function"]["name"] for s in schemas}
        assert names == {"search", "fetch"}
        for s in schemas:
            assert s["type"] == "function"

    def test_tools_to_dict_works_with_react_agent(self):
        """ToolSpec dicts are drop-in replacements for {name: callable} dicts."""
        from brain.patterns import ReActAgent
        from brain.providers import LocalEchoProvider

        @tool("Search")
        def search(query: str) -> str:
            return f"[result: {query}]"

        agent = ReActAgent(
            tools=tools_to_dict([search]),
            provider=LocalEchoProvider(),
            max_steps=3,
        )
        result = agent.run("What is RAG?")
        assert result.ok


# ---------------------------------------------------------------------------
# Type mapping
# ---------------------------------------------------------------------------


class TestTypeMapping:
    def test_float_maps_to_number(self):
        @tool("Compute")
        def compute(value: float) -> float:
            return value

        assert compute.parameters["properties"]["value"]["type"] == "number"

    def test_bool_maps_to_boolean(self):
        @tool("Toggle")
        def toggle(enabled: bool) -> bool:
            return enabled

        assert toggle.parameters["properties"]["enabled"]["type"] == "boolean"

    def test_list_maps_to_array(self):
        @tool("Process")
        def process(items: list) -> list:
            return items

        assert process.parameters["properties"]["items"]["type"] == "array"

    def test_dict_maps_to_object(self):
        @tool("Store")
        def store(data: dict) -> dict:
            return data

        assert store.parameters["properties"]["data"]["type"] == "object"
