"""在创建后台任务或加载模型前检查必需的配置。"""

from fastapi import HTTPException

from nia.utils.config import Config, LLMProvider


def require_llm_configured() -> None:
    if Config.LLM_PROVIDER is not LLMProvider.OLLAMA and not Config.get_llm_config().get("api_key"):
        name = {
            LLMProvider.DEEPSEEK: "DEEPSEEK_API_KEY",
            LLMProvider.OPENAI: "OPENAI_API_KEY",
            LLMProvider.QWEN: "QWEN_API_KEY",
        }.get(Config.LLM_PROVIDER, "API Key")
        raise HTTPException(503, f"主力模型未配置：请在后端环境中设置 {name}，然后重启服务。")
