# 复现实验 · 上游工具调用

参考 [LangChain Text-to-SQL Agent](https://github.com/langchain-ai/text-to-sql-agent/tree/c9149bd37bd59d422b68940e3050ac033fc4ca7f) 的查表、读取结构、检查、执行及重试流程。上游 README 标注 MIT，固定版本未附单独许可文件。此目录只提供独立编写的回放脚本，不分发上游源码、提示词或数据库。

在单独的 Python 3.12 虚拟环境里，从本目录执行以下命令。只在干净的示例库上运行，勿替换成业务数据库。脚本检查 Git 版本、agent.py 差异及数据库摘要。

```bash
git clone https://github.com/langchain-ai/text-to-sql-agent.git upstream
git -C upstream checkout --detach c9149bd37bd59d422b68940e3050ac033fc4ca7f
curl -fL https://raw.githubusercontent.com/lerocha/chinook-database/master/ChinookDatabase/DataSources/Chinook_Sqlite.sqlite -o upstream/chinook.db
python -m pip install -r replay-requirements.txt
python replay.py upstream
```

原版 create_sql_agent、LangChain 工具、SQLite 实际执行。模型替身发出预设工具调用，检查器模型回显 SQL。第二题故意提供一个不存在的列，确认工具返回错误，再发出预设的正确查询。此实验只能证明调用链、错误回传和数据库结果，不评估 Claude 生成 SQL、查错或自主修复的能力。见 [输出](replay.json)。

新项目针对另一个问题设计：SQL 正常执行也可能重复计入订单。新项目的对照组是手写的直接关联查询，不是上游模型成绩。
