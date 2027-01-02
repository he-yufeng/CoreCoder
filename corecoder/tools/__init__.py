"""Tool registry."""

from .agent import AgentTool
from .bash import BashTool
from .claude_mem import ClaudeMemClient, ClaudeMemTool, load_claude_mem_tools
from .edit import EditFileTool
from .glob_tool import GlobTool
from .grep import GrepTool
from .read import ReadFileTool
from .todo import TodoWriteTool
from .write import WriteFileTool

ALL_TOOLS = [
    BashTool(),
    ReadFileTool(),
    WriteFileTool(),
    EditFileTool(),
    GlobTool(),
    GrepTool(),
    TodoWriteTool(),
    AgentTool(),
]

__all__ = [
    "ALL_TOOLS",
    "ClaudeMemClient",
    "ClaudeMemTool",
    "load_claude_mem_tools",
]
