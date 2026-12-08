"""The research team (ADR-0013): a main agent, four specialists, skills and tools.

The design follows TradingAgents (https://github.com/TauricResearch/TradingAgents,
Apache-2.0); the code and the instructions here are FinGraph's own.
"""

from .evidence import Ledger
from .messages import Reply, ToolCall
from .team import ResearchResult, run_research

__all__ = ["Ledger", "Reply", "ToolCall", "ResearchResult", "run_research"]
