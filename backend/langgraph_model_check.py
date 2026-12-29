"""An explicit structured-reply check for the selected text model."""
from __future__ import annotations

import os
from typing import Literal


def verify(configuration: dict) -> dict:
    # Only the selected endpoint may receive the synthetic challenge.
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    os.environ["LITELLM_TELEMETRY"] = "False"
    from litellm import acompletion
    from pydantic import BaseModel
    from pydantic_ai import Agent, PromptedOutput
    from pydantic_ai.messages import ModelResponse, TextPart
    from pydantic_ai.models.function import FunctionModel

    class ModelReceipt(BaseModel):
        contract: Literal["r52-text-v1"]
        result: Literal["ready"]

    endpoint = configuration["endpoint"].rstrip("/")
    if endpoint.endswith("/chat/completions"):
        endpoint = endpoint[:-len("/chat/completions")]

    async def ask(_messages, _info):
        response = await acompletion(
            model="openai/" + configuration["model"], api_base=endpoint,
            api_key=configuration["api_key"], stream=False, num_retries=0, timeout=45,
            response_format={"type": "json_object"},
            messages=[{"role": "user", "content":
                       'Return this exact JSON object without Markdown: {"contract":"r52-text-v1","result":"ready"}'}],
        )
        content = response.choices[0].message.content
        if not isinstance(content, str):
            raise ValueError("结构化模型回执为空。")
        return ModelResponse(parts=[TextPart(content)])

    model = FunctionModel(ask, model_name="r52-configured-api")
    agent = Agent(model, output_type=PromptedOutput(ModelReceipt), retries=0)
    receipt = agent.run_sync("Verify the synthetic R52 text receipt.").output
    return {"ok": True, "model": configuration["model"], "receipt": receipt.model_dump()}

