"""A fake LangChain chat model standing in for Groq in tests (no network)."""
import json
import re
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda


class FakeGroq(BaseChatModel):
    bad_email: bool = False
    schema_columns: list = []
    calls: list = []

    @property
    def _llm_type(self) -> str:
        return "fake-groq"

    def bind_tools(self, tools, **kw):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kw):
        self.calls.append("chat")
        if any(isinstance(m, ToolMessage) for m in messages):
            tool_out = [m for m in messages if isinstance(m, ToolMessage)][-1].content
            msg = AIMessage(content=f"Based on the tools: {tool_out[:60]}")
        elif "churn analyst agent" in str(messages[0].content):
            msg = AIMessage(content="", tool_calls=[{"name": "dashboard_summary", "args": {}, "id": "call_1"}])
        else:
            msg = AIMessage(content="Customers on this plan show weaker engagement, so a targeted perk fits. It is not a guarantee of retention.")
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def with_structured_output(self, schema, **kw):
        def run(msgs):
            self.calls.append("structured:" + schema.__name__)
            text = " ".join(str(m.content) for m in msgs)
            if schema.__name__ == "SchemaGuess":
                return schema(domain="video_streaming", columns=self.schema_columns)
            if schema.__name__ == "EmailCopy":
                if self.bad_email:
                    return schema(subject="Your churn risk", body="Hi {first_name}, our model predicts churn. {offer} guaranteed 99% off!")
                return schema(subject="A little thank-you from us",
                              body="Hi {first_name},\n\nThanks for being on the {plan} plan. We would love to share: {offer}.\n\nReply to claim it.\n\nBest,")
            if schema.__name__ == "ReviewText":
                return schema(summary="The selected model separates churners from stayers reasonably.", cautions=["Validate before acting."])
            if schema.__name__ == "InsightText":
                return schema(insights=["Insight one", "Insight two", "Insight three"], next_actions=["Act one", "Act two"])
            raise AssertionError(schema)
        return RunnableLambda(run)
