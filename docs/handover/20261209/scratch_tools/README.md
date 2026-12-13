# scratch_tools：Claude 在 p5 实机或演练中使用的临时工具（原件在 Claude 的 scratchpad 中）

这些脚本**不属于产品代码**，没有经过产品级审查，只用于复现历史测试和理解证据。运行任何会访问京东的脚本都需要用户授权。

| 文件 | 用途 | 是否访问京东 |
|---|---|---|
| `regress.ps1` | 在沙箱中运行全套离线回归（`-Sandbox <新的短路径目录>`；**会先删除已存在的同名沙箱目录**，务必传一个新目录） | 否 |
| `rtdigest.py` | 计算运行包摘要：`python -I rtdigest.py <runtime>`，输出「文件数 摘要16位」 | 否 |
| `l1_jump.py` | P5-2 L1 单次跳页实测脚本（第 1 页跳到第 3 页） | **是** |
| `r3_probe.py` | R3 只读结构探查 | **是** |
| `r3b_local.py` | R3-B 本地 127.0.0.1 复现（静态副本加注入的倒计时） | 否（只用本地页面） |
| `l2_prep.py` / `l2_verify.py` | L2 前快照与基线核对、L2 后核对 | 否 |
| `l2_guard/sitecustomize.py` | 审计钩子守卫：用 `PR_L2_FORBID` 传入 `|` 分隔的路径前缀，fail-closed；通过 PYTHONPATH 注入（`python -I` 会忽略它） | — |
| `l2_guard_check.py` | 守卫的阳性对照：必须先确认读取正式 Runtime 被拦截 | 否 |
| `p5_rehearsal.py` | 补丁演练快照（`snap` / `cmp`，含历史事实断言） | 否 |

脚本里写死了一些路径（`C:\PR5R`、`C:\PR423\…` 等），复用前要检查并修改。
