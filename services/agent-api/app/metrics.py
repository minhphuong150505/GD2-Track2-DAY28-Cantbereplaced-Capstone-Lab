from prometheus_client import Counter, Histogram

AGENT_CHATS_TOTAL = Counter(
    "day28_agent_chats_total",
    "Total agent chat requests by outcome",
    ["outcome"],
)

AGENT_CHAT_SECONDS = Histogram(
    "day28_agent_chat_seconds",
    "Latency of agent chat requests in seconds",
)

AGENT_TOOL_DENIED_TOTAL = Counter(
    "day28_agent_tool_denied_total",
    "Total denied tool calls by tool and role",
    ["tool", "role"],
)
