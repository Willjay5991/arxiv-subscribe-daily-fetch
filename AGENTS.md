# arXiv 每日论文智能筛选器

本仓库是一个 Python 3.10+ 命令行工具，只依赖标准库。它接收导出的 arXiv `title/abstract` 邮件或通过 POP3 获取订阅邮件，按研究主题预筛，再用 DeepSeek 语义重排并生成中文解读，最终写出 Markdown 日报和配套 BibTeX。

## 代码入口

| 要改什么 | 从哪里开始 |
| --- | --- |
| 邮件解析和合并 | `arxiv_digest.py` 中的 `parse_arxiv_email()`、`merge_papers()` 和 `Paper` 数据类 |
| 主题和筛选数量 | `topics.json` 配置核心词、加分词、排除词和各阶段的数量上限，`arxiv_digest.py` 中的 `select_candidates()` 执行预筛，`rank_with_deepseek()` 执行语义重排 |
| 本期研究总览 | `research_overview.py` 定义提示词、响应校验和 Markdown 渲染，`arxiv_digest.py` 中的 `generate_overview()` 调用模型 |
| 日报与 BibTeX | `arxiv_digest.py` 中的 `write_reports()` 组织输出，`_markdown_paper()` 渲染重点论文条目，`bibtex_entry()` 渲染对应 BibTeX 条目 |
| 自动收件和补跑 | `arxiv_digest.py` 中的 `run_mail_digest()` 是 POP3 入口，`mail_source.py` 管理收件、归档和 SQLite 索引，`mail_config.json` 配置服务器和邮件主题前缀，`fetch-today-arxiv.bat` 是 Windows 启动脚本 |

## 维护时保留的行为

- 两种输入都通过 `write_reports()` 写出日报，有候选时由 `complete_reports()` 调用 DeepSeek。`report_selection()` 决定重点论文与观察项，研究总览和 BibTeX 都使用同一批重点论文。默认最多选出 10 篇重点论文和 5 篇观察项。
- 每篇重点论文的「原始摘要」与 BibTeX 的 `abstract` 都来自 `Paper.abstract`，即从邮件正文解析出的英文摘要。源邮件缺少摘要时，Markdown 显示「邮件未提供摘要」，BibTeX 保留空字段及说明。修订通知仍可按标题参与筛选，对方法和结果的描述须有摘要作为依据。
- 邮件内容和模型响应都是不可信输入。修改模型输出字段时同步更新 JSON 校验，保持总览引用的 arXiv ID 限于入选论文。逐篇结果或总览校验失败时保留已生成的正式日报。
- POP3 模式按北京时间收件日归档，优先取邮件头中最上层可解析且带时区的 `Received`，其次取 `Date`。同日多封邮件按去掉版本号的 arXiv ID 合并，优先保留带摘要的记录。收件缓存和日报完成状态独立保存，跳过已完成日报前还会核对 Markdown 和 BibTeX 的文件哈希。
- `reports/` 存放日报和 BibTeX，子目录 `archive/` 和 `.cache/` 保存输入及中间结果。将这些生成文件和本地凭据留在版本控制之外，排查时避免输出凭据内容。配置方式见 `README.md`。

## 执行与验证

从仓库根目录运行以下命令。两条命令都可离线运行，无需邮箱或 DeepSeek 凭据。

```powershell
python -m unittest discover -s tests
python arxiv_digest.py "cs daily Subj-class mailing 200081 201.eml" --dry-run
```

`tests/test_arxiv_digest.py` 覆盖邮件解析、筛选、模型校验和日报渲染。`tests/test_mail_source.py` 用模拟 POP3 验证收件、重复运行和失败恢复。验证 Markdown 或 BibTeX 格式时，可调用 `write_reports()`，为它提供测试用的排名和总览数据，并把输出写入临时目录。

实际收件使用 `python arxiv_digest.py --fetch-mail`。用 `--date YYYY-MM-DD` 指定收件日，用 `--force` 重新生成已成功产出的日报。POP3 模式的 `--dry-run` 仍会连接邮箱并写入收件缓存。离线检查使用上面的 `.eml` 命令，该模式只解析和预筛。
