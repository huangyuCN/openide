# OpenIDEA Proto 导入修复

遇到 Buf 的「imported file does not exist」时，把光标放在报错的 import 上，按 **⌥Enter → 添加 Proto 导入目录**。同名依赖存在于多个目录时，菜单分别列出候选。选择后先用 Buf 校验，再保存个人配置并重新检查已打开的文件。

## 团队安装

将 ZIP 解压到固定目录。需要 Python 3.10 或以上和 Buf 1.75 或以上。已验证 macOS、OpenIDEA 0.1.56 和 Buf 1.75.0。

在 OpenIDEA 打开 **Settings → Languages & Frameworks → Language Servers → Global → Protocol Buffers → Buf**，将 **Executable Path** 填为解压出来的 **openidea-proto-fix** 的绝对路径，点 **Apply**。如果解压工具丢失了执行权限，在解压目录的终端执行 `chmod +x openidea-proto-fix`。

若项目在应用全局设置前已经打开，先确认当前文件的 Buf 已处于运行状态，再使用快速修复。

默认使用 OpenIDEA 在 macOS 已安装的 Buf，找不到时再查 PATH。也可以在 Buf 的 **Startup → Environment variables** 配置 OPENIDEA_PROTO_BUF 指向实际的 Buf 可执行文件。此组件通过语言服务器协议提供 OpenIDEA 的原生修复菜单。

## 适用范围与恢复

- 查找项目或工作树里已有的 `.proto`。若 Makefile 同时声明了 `-I.` 和相邻目录，也识别相邻目录中与 import 完全匹配的文件。支持直接写路径，以及 `atlas-game-layout` 使用的简单变量、`dir` 和 `abspath` 写法。组件只读取 Makefile 文本。若依赖尚未下载，先补齐依赖。编辑过的协议文件请先保存。
- 每个工作树独立存档，默认位置为 ~/.openidea-proto-import-fix/。已有 buf.yaml、buf.work.yaml 或项目专用 Buf 启动参数时，由原来的 Buf 配置处理。
- 如需恢复默认，在 Buf 设置中清空 **Executable Path** 并点 **Apply**。

## 更新

更新时用新版 ZIP 中的文件覆盖原安装目录，再重启项目的 Buf 语言服务器。也可以把 **Executable Path** 指向新版解压目录并点 **Apply**。

## 本地验证

在解压目录运行 `python3 -B -m unittest -v`。如果 Buf 未由 OpenIDEA 安装，且不在 PATH 里，运行前将 `OPENIDEA_PROTO_BUF` 设为 Buf 的绝对路径。
