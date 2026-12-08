# openide
OpenIDEA配置和插件

## 内容

- [`config/settings.toml`](config/settings.toml) 保存 Gradianto Nature Green 界面、JetBrains Mono 字体，以及四套自定义编辑器配色，含现在使用的「Monokai · 脚本增强」。
- [`tools/proto-import-fix`](tools/proto-import-fix) 提供 Proto 导入快速修复 v0.1.1 的启动脚本、源码和集成测试。
- [`tools/makefile-highlighter`](tools/makefile-highlighter) 提供 Makefile 语义高亮组件，配合编辑器配色区分目标、命令和变量。

## 在另一台 Mac 上恢复

先把仓库克隆到固定目录。下文配置里的程序路径要填写克隆后的绝对路径。

### 字体、主题和配色

1. 安装并启动一次 OpenIDEA。在 **Settings → Plugins → 齿轮菜单 → Import IntelliJ Theme from File…** 导入 Gradianto 的 JetBrains Marketplace ZIP，选择 **Gradianto Nature Green**。[主题下载](https://plugins.jetbrains.com/plugin/12334-gradianto) · [OpenIDEA 主题文档](https://openidea.sh/en/guide/themes#intellij-themes)
2. 退出 OpenIDEA，备份 `~/Library/Application Support/ai.l0ng.openidea/settings.toml`。将 [`config/settings.toml`](config/settings.toml) 中的 `[appearance]` 和 `[editor]` 两节替换到本机设置的对应位置。其他设置节保留本机的内容。
3. 重新打开 OpenIDEA。在 **Settings → Appearance & Behavior → Appearance** 检查主题和编辑器配色。

### Proto 导入快速修复

在 **Settings → Languages & Frameworks → Language Servers → Global → Protocol Buffers → Buf** 安装 Buf，将 **Executable Path** 指向 `tools/proto-import-fix/openidea-proto-fix`，点 **Apply**。需要 Python 3.10 或更新版本。打开报错的 `.proto` 文件，把光标放到 `import` 上，按 **⌥Enter** 后选择 **添加 Proto 导入目录**。[安装、恢复和验证](tools/proto-import-fix/README.md)

### Makefile 语义高亮

在仓库根目录执行以下命令，为高亮组件安装 Pygments。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r tools/makefile-highlighter/requirements.txt
```

退出 OpenIDEA，在本机 `settings.toml` 中加入下列配置。若已经存在同名设置节，更新该节即可。

```toml
[languageServers.makefile-colors]
command = "/绝对路径/openide/.venv/bin/python"
args = ["-B", "/绝对路径/openide/tools/makefile-highlighter/server.py"]
languages = ["makefile"]
```

重新打开 OpenIDEA，确认 **Settings → Languages & Frameworks → Makefile** 中启用了 `makefile-colors`。

### OpenAPI 预览

在 OpenIDEA 插件市场安装 **OpenAPI**（`aritti.openapi`）。连接测试服务的权限按使用场景在各自电脑上开启。[插件说明](https://github.com/arnaud-ritti/openidea-plugins/blob/main/plugins/openapi/README.md#permissions)
