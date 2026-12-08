# ComfyUI Studio

ComfyUI Studio 是运行在 Windows 上的网页绘图工作台。通过浏览器配置 Anima、编辑生成草稿、交接参考素材并查看生成记录。本次发布仅包含 **Anima** 模型模块，保留全部六个通用插件；不提供 EXE，不捆绑 ComfyUI 或模型权重。

## 下载与启动

1. 安装 **Python 3.12**（含 Windows Python Launcher），另外安装并启动 ComfyUI，准备 Anima 底模、文本编码器和 VAE。
2. 从 [Releases](https://github.com/xiaoyang117/comfyui-studio/releases/latest) 下载 `ComfyUI-Studio-Anima-*.zip` 并解压。双击 `启动.cmd`，首次运行会安装网页依赖。
3. 打开 `http://127.0.0.1:8818/`，在「ComfyUI 连接」保存地址，再到「模型模块 → Anima → 配置」创建预设，最后进入「生成」。详见[快速上手](docs/快速上手.md)。

只想从本机访问，可以用 `scripts/start.ps1` 启动，它默认监听 `127.0.0.1:8189`。`启动.cmd` 默认开放到局域网；工作台不要求账号，同一部署共享草稿、参考图和生成记录。**不要把未经访问保护的工作台直接暴露到公网。** 接入配置、密钥和管理操作仅在服务器本机管理地址提供。详见[网络访问与权限](docs/免登录网络工作台.md)。

## 内置通用插件

| 插件 | 用途 |
| --- | --- |
| LoRA 超市 | 搜索、下载并关联 LoRA；管理本地 LoRA 和激活词。 |
| [角色特征查询](extensions/character_traits/README.md) | 离线查角色和外观标签，选好后写入草稿。 |
| [二次元服装参考](extensions/anime_wardrobe/README.md) | 查服装词或交接参考图。 |
| [姿势库](extensions/pose_library/README.md) | 查多视角姿势、收藏和交接参考素材。 |
| 任务统计 | 按状态汇总最近生成记录。 |
| 工作台便笺 | 在本机保存提示词、参数和工作流备忘。 |

服装与姿势插件附带索引，不附带图库或缩略图。角色特征查询附带独立离线索引。

素材可以按**图片、文字或 LoRA**交接：先选接收模块，再选草稿位置。LoRA 只引用 ComfyUI 已识别且适配当前预设的文件；激活词走单独的文字选框，不会随文件一起写入，也不会自动出图。侧栏自带的「LoRA 管理」不依赖超市启用，只负责查看和删除可管理的文件。

## 文档

- 使用：[使用说明](使用说明.md) · [LoRA 超市](docs/C站LoRA使用指南.md) · [Anima 角色与激活词](docs/Anima角色与激活词.md) · [参考图生成提示词](docs/参考图生成提示词.md)
- 开发参考：[架构说明](docs/架构与开发.md) · [模型模块制作指南](docs/模型模块制作指南.md) · [通用插件制作指南](docs/通用插件制作指南.md)
- 备份：更新、迁移前请先停止工作台并备份整个 `data/`。不要把 `data/`、密钥、生成记录、私人图库或模型权重提交到仓库。
