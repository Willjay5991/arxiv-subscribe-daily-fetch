# arXiv 每日论文智能筛选器

支持通过 POP3 自动读取学校邮箱，或输入从 Foxmail 等客户端导出的 arXiv `title/abstract` 日报（`.eml`）。工具会先按你的研究主题预筛，再调用 DeepSeek API 进行语义重排和中文概要生成。输出为含“本期研究总览”的 Markdown 日报及其配套 BibTeX。

## 自动读取 Foxmail 使用的学校邮箱

在项目目录中运行（无需安装第三方依赖）：

```powershell
cd C:\Users\yjiedu\Desktop\codex
$env:ARXIV_MAIL_USER = '与Foxmail中一致的邮箱登录用户名'
$env:DEEPSEEK_API_KEY = '你的DeepSeek API密钥'
python .\arxiv_digest.py --fetch-mail
```

## 保存本地凭据（可选）

如果不想每次输入，可在项目目录创建以下三个隐藏文本文件；每个文件只放一行对应的值，保存为 UTF-8：

| 文件 | 内容 |
| --- | --- |
| `.arxiv_mail_user` | 学校邮箱登录名 |
| `.arxiv_mail_password` | 邮箱密码或客户端授权码 |
| `.deepseek_api_key` | DeepSeek API 密钥 |

例如，在 Foxmail 登录名为 `name@nwpu.edu.cn` 时，`.arxiv_mail_user` 的内容只有该登录名；不要加引号、变量名或其他文字。三份文件已被 `.gitignore` 忽略，不会进入日报、缓存或版本控制。创建后直接运行 `python .\arxiv_digest.py --fetch-mail` 即可。

环境变量 `ARXIV_MAIL_USER`、`ARXIV_MAIL_PASSWORD` 和 `DEEPSEEK_API_KEY` 的优先级高于同名本地文件，适合临时替换。若两者均未设置，程序才会交互询问。可用 `--mail-user-file`、`--mail-password-file` 和 `--api-key-file` 指向其他文件。

这些文件是本机明文凭据。请只保存在你自己的 Windows 账户目录，避免同步到网盘、邮件附件或公共仓库；如果电脑有其他账户可访问该目录，请改用环境变量或系统凭据管理工具。

服务器配置在 `mail_config.json`：`mail.nwpu.edu.cn`，SSL 端口 `995`，连接和读取超时 `60` 秒。程序验证证书和主机名。主题按前缀匹配：配置写稳定前缀 `cs daily Subj-class mailing`（自动解码主题并规范化空白），以该前缀开头、后接空格和序号的主题都会命中，arXiv 订阅序号变化无需改配置；末尾的 `*` 会被忽略，仅作显式标注。同一天多封邮件会合并、按论文 ID 去重，优先保留有摘要的记录。

“当天”指北京时间的接收日期，采用邮件最上层可解析的 `Received` 时间。缺失时使用 `Date` 并提示；无法找到带时区的有效日期时跳过并提示。网络模式的报告按这一日期命名。

补取某天的邮件：

```powershell
python .\arxiv_digest.py --fetch-mail --date 2026-09-06
```

先测试收件和规则筛选，不调用 DeepSeek：

```powershell
python .\arxiv_digest.py --fetch-mail --dry-run
```

网络模式的 `--dry-run` 仍保存已下载邮件和收件索引，便于正式运行时复用；不生成日报或记录报告完成。手动 `.eml` 模式的 `--dry-run` 不写文件。

首次运行会扫描所有历史邮件头并显示进度；服务器永久保留的邮件较多时，需要等待。后续通过 UIDL 识别新增邮件，通常只读取新增邮件头和命中的正文。若服务器不支持 TOP，会完整读取邮件进行检查；若不支持 UIDL，会每次扫描全部邮件头，并读取命中邮件正文用于可靠去重，因此会更慢。

重复运行且输入与主题配置未变化时，会跳过已经成功生成且文件完整的日报，避免重复调用 API。修改主题配置、收到当日新邮件或输出文件缺失/变化时会重新生成。也可手动强制重跑：

```powershell
python .\arxiv_digest.py --fetch-mail --force
```

收件索引、唯一命名的原邮件、当天主题配置及候选缓存在 `reports/archive/mail/<账号指纹>/`，索引中的“已下载”与“已成功生成”分别记录。连接中断后重新运行可继续扫描/下载；DeepSeek 失败后重跑会复用原邮件，但语义排序会重新执行。每次网络运行仍会连接邮箱检查新增邮件。当天没有目标邮件时只给提示，不覆盖已有日报。

POP3 操作不发送删除命令，服务器上的邮件副本会保留；收取行为是否影响服务器端已读标志取决于服务器。若提示邮箱被占用，可等 Foxmail 收取完成后重试。这里不创建 Windows 定时任务。

## 手动处理导出的邮件

本项目只需要 Python 3.10+，没有需要安装的第三方包。

1. 复制并按需编辑 [topics.json](topics.json)。核心词、加分词、排除词与数量都在此文件中维护。
2. 通过本地 `.deepseek_api_key` 文件保存密钥，或在 PowerShell 中临时配置（只对当前窗口有效）：

   ```powershell
   $env:DEEPSEEK_API_KEY = '你的密钥'
   ```

   默认会自动读取 `.deepseek_api_key`；无需额外传入参数。
3. 处理一封邮件：

   ```powershell
   python .\arxiv_digest.py '.\cs daily Subj-class mailing 200081 201.eml'
   ```

运行成功后会生成：

- `reports/YYYY-MM-DD.md`：顶部为仅基于入选论文标题与摘要生成的“本期研究总览”，含主题分布、方法路线、贡献与证据边界、待验证研究线索和优先阅读顺序；随后是最多 10 篇重点论文及最多 5 篇观察项。每篇重点论文附上邮件中的原始英文摘要，缺失时标明“邮件未提供摘要”。
- `reports/YYYY-MM-DD.bib`：重点论文的 arXiv BibTeX（含邮件中的原始英文摘要），可导入 Zotero 或 LaTeX；源邮件未提供摘要的修订通知会保留空字段并注明原因。
- `reports/archive/`：输入邮件和当天主题配置的副本。
- `reports/.cache/`：API 处理前保存的候选论文；API 临时失败时可保留此数据进行排查或重跑。

## 检查预筛结果而不调用 API

```powershell
python .\arxiv_digest.py '.\cs daily Subj-class mailing 200081 201.eml' --dry-run
```

该命令会显示总解析数、规则候选数和排名前十的规则候选，不创建报告、不读取 API 密钥。

## 主题维护

`topics.json` 默认聚焦领域自适应、迁移学习与无监督学习，并把世界模型限定在迁移/适应/泛化语境。所有模态都能进入候选。添加不感兴趣的英文短语到 `exclude_terms` 即可排除；调高某项的 `weight` 可提高其排序优先级。

论文标题和摘要仅作为不可信数据提供给模型；arXiv 的“replaced with revised version”等通知在邮件中本来就不带摘要，工具会保留其标题和链接。程序要求模型以 JSON 返回，验证逐篇结果和总览引用都只涉及入选论文；无摘要论文不能支持方法、结果或研究线索。每批默认只处理 8 篇，网络中断会自动重试两次；逐篇摘要或总览最终失败时不会覆盖既有 Markdown/BibTeX 成品。
