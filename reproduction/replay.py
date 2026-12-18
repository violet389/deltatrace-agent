"""Run the pinned upstream agent/tools with deterministic chat responses, no service calls."""

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

REV = "c9149bd37bd59d422b68940e3050ac033fc4ca7f"
SHA = "7651ba378ac2fcd0dfc3c66fb101f7a7eed3ba39a612ec642b96e20702061f15"
CASES = [
    (
        "How many customers are from Canada?",
        "Customer",
        "SELECT COUNT(*) FROM Customer WHERE Country='Canada'",
        "[(8,)]",
    ),
    (
        "Which three countries have the highest invoiced sales?",
        "Invoice",
        "SELECT BillingCountry,ROUND(SUM(Total),2) AS sales FROM Invoice GROUP BY BillingCountry ORDER BY sales DESC LIMIT 3",
        "[('USA', 523.06), ('Canada', 303.96), ('France', 195.1)]",
    ),
]


class Replay(BaseChatModel):
    table: str
    sql: str
    retry: bool

    @property
    def _llm_type(self):
        return "offline-script"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        # SQLDatabaseToolkit's checker also calls the chat model.
        done = [m for m in messages if isinstance(m, ToolMessage)]
        if len(messages) == 1 and "double check" in messages[0].content.lower():
            answer = AIMessage(content=messages[0].content.strip().split("\n")[0])
        else:
            steps = [
                ("sql_db_list_tables", {"tool_input": ""}),
                ("sql_db_schema", {"table_names": self.table}),
            ]
            queries = (
                ["SELECT missing_column FROM Invoice LIMIT 1"] if self.retry else []
            ) + [self.sql]
            for sql in queries:
                steps += [
                    ("sql_db_query_checker", {"query": sql}),
                    ("sql_db_query", {"query": sql}),
                ]
            i = len(done)
            if i == len(steps):
                answer = AIMessage(content=done[-1].content)
            else:
                name, args = steps[i]
                if name == "sql_db_query":
                    args = {"query": done[-1].content}
                answer = AIMessage(
                    content="",
                    tool_calls=[{"name": name, "args": args, "id": f"call_{i}"}],
                )
        return ChatResult(generations=[ChatGeneration(message=answer)])


def main(root):
    commit = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()
    if (
        commit != REV
        or hashlib.sha256((root / "chinook.db").read_bytes()).hexdigest() != SHA
    ):
        raise ValueError("Check the upstream revision and the database SHA in README.")
    subprocess.run(
        ["git", "-C", str(root), "diff", "--exit-code", "HEAD", "--", "agent.py"],
        check=True,
    )
    spec = importlib.util.spec_from_file_location("upstream", root / "agent.py")
    upstream = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upstream)
    results = []
    for i, (question, table, sql, expected) in enumerate(CASES):
        with patch.object(
            upstream,
            "ChatAnthropic",
            return_value=Replay(table=table, sql=sql, retry=bool(i)),
        ):
            graph = upstream.create_sql_agent()
            output = graph.invoke({"messages": [("user", question)]})["messages"]
        calls = [m for m in output if isinstance(m, ToolMessage)]
        assert table in calls[0].content and "CREATE TABLE" in calls[1].content
        if i:
            assert "no such column" in calls[3].content
        assert output[-1].content == expected, output[-1].content
        results.append(
            {
                "question": question,
                "tools": [m.name for m in calls],
                "scripted_retry": bool(i),
                "actual_sql": calls[-2].content,
                "result": output[-1].content,
            }
        )
    print(
        json.dumps(
            {
                "upstream": REV,
                "database_sha256": SHA,
                "model": "scripted; no LLM",
                "runs": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("reference", type=Path)
    main(parser.parse_args().reference.resolve())
