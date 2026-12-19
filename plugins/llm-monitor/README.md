# llm-monitor — 实时监控背后的大模型

Hermes 插件 + 独立实时面板，无侵入采集模型与运行状态。

## 安装位置

  插件     ~/.hermes/plugins/llm-monitor/
             ├── plugin.yaml   清单（5 个钩子）
             ├── __init__.py   采集 + 斜杠命令 + 快照渲染
             └── monitor.py    独立实时面板（终端 UI）
  命令     ~/.local/bin/llm-monitor  （已在 PATH）
  数据     ~/.hermes/llm-monitor/samples.jsonl

## 两种使用方式

### 1. 独立终端窗口（推荐，实时刷新）

  llm-monitor              # 实时面板，默认 1.5s 刷新
  llm-monitor --interval 0.5
  llm-monitor --once       # 单次快照
  llm-monitor --raw        # 最近 30 条原始采样

另开一个终端窗口跑 `llm-monitor`，对话窗口继续正常使用。

### 2. 对话内斜杠命令

  /llm-monitor          快照面板
  /llm-monitor live     实时刷新（Ctrl-C 退出）
  /llm-monitor stats    详细统计（按模型/provider 分解）
  /llm-monitor raw      最近 20 条原始采样
  /llm-monitor clear    清空采样数据
  /llm-monitor path     数据文件路径

## 监控内容

  模型 / Provider / Endpoint / API Mode / Platform
  API 调用次数、工具调用次数（含错误数）、会话数
  Token：输入 / 输出 / 缓存读 / 缓存写 / 推理 + 分布条
  耗时：平均、最近、Finish reason、距上次活动（活跃/空闲/静默）
  模型与 Provider 分布、最近工具调用明细

## 采集机制

纯插件钩子，无侵入、无网络请求、无 agent 开销：

  pre_api_request   记录请求：model/provider/base_url/api_mode/
                    message_count/tool_count/approx_input_tokens
  post_api_request  记录响应：api_duration/finish_reason/usage 五项 token
  post_tool_call    记录工具：name/duration_ms/是否报错
  on_session_start  会话开始
  on_session_end    会话结束

写入 JSONL，监控进程 tail 该文件，互不阻塞。

## 启用/禁用

  hermes plugins disable llm-monitor
  hermes plugins enable llm-monitor

插件启用状态在 config.yaml 的 `plugins.enabled` 列表。

## 注意事项

  - 新启用插件后需开启新会话生效（钩子在 agent 启动时注册）
  - 数据文件超过 8MB 自动轮转为 samples.jsonl.old
  - `llm-monitor` 面板为只读，不修改任何 agent 状态
  - 面板用 ANSI 清屏刷新，需要真终端（TTY）；非 TTY 环境自动降级为逐帧输出
