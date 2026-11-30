"""Run inside the API container to verify each configured deployment with managed identity."""

import asyncio

import httpx
from azure.identity.aio import DefaultAzureCredential

from app.model_catalog import list_runtime_models
from app.config import get_settings
from app.foundry.parsing import response_text


async def main() -> None:
    settings = get_settings()
    models = await list_runtime_models()
    async with DefaultAzureCredential() as credential, httpx.AsyncClient(timeout=300) as client:
        token = await credential.get_token("https://ai.azure.com/.default")
        for model in models:
            provider = model["provider"]
            headers = {"Authorization": f"Bearer {token.token}"}
            if provider == "foundry":
                endpoint = settings.foundry_responses_endpoint
                body = {
                    "model": model["name"],
                    "input": "Reply with the single word OK.",
                    "max_output_tokens": 256,
                }
            else:
                endpoint = (settings.foundry_anthropic_endpoint or "").rstrip("/")
                if endpoint.endswith("/anthropic"):
                    endpoint += "/v1/messages"
                headers["anthropic-version"] = "2023-06-01"
                body = {
                    "model": model["name"],
                    "messages": [{"role": "user", "content": "Reply with the single word OK."}],
                    "max_tokens": 256,
                }
            if not endpoint:
                raise RuntimeError(f"No endpoint configured for {provider}")
            response = await client.post(endpoint, headers=headers, json=body)
            if response.is_error:
                raise RuntimeError(
                    f"{provider}/{model['name']}: HTTP {response.status_code}: "
                    f"{response.text[:1000]}"
                )
            payload = response.json()
            if payload.get("error") or payload.get("status") == "failed":
                raise RuntimeError(f"{provider}/{model['name']}: {payload}")
            text = response_text(payload) if provider == "foundry" else "".join(
                item.get("text", "")
                for item in payload.get("content", [])
                if item.get("type") == "text"
            )
            if not text.strip():
                raise RuntimeError(f"{provider}/{model['name']}: no generated text returned")
            print(f"PASS {provider}/{model['name']}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
