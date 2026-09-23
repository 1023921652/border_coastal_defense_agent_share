"""天气查询子代理（内层 LLM agent）。

对外暴露：
- route_to_weather: LangChain @tool，主 agent 调用入口

范围：仅天气查询（实时/预报/预警）。兜底对话（身份询问/闲聊/开发中功能）
由主 agent SYSTEM_PROMPT 自处理，不走本子代理。

内部组件：
- agent.py: 内层 agent 工厂 + 单例（WEATHER_TOOLS 4 个天气工具）
- service.py: 编排（参数校验 → inner agent.ainvoke → 取最终 content）
- tools.py: route_to_weather @tool
- prompts.py: 内层 system_prompt
- exceptions.py: 业务异常
"""
from app.agent.subagent.weather.exceptions import (
    NoWeatherRequestError,
    WeatherAgentBuildError,
    WeatherError,
    WeatherInvokeTimeoutError,
    WeatherResultParseError,
)
from app.agent.subagent.weather.tools import route_to_weather

__all__ = [
    "route_to_weather",
    "WeatherError",
    "WeatherAgentBuildError",
    "NoWeatherRequestError",
    "WeatherInvokeTimeoutError",
    "WeatherResultParseError",
]
