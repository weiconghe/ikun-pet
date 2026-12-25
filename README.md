# ikun-pet 🐔

ZCode 的坤坤桌宠插件：一只趴在屏幕右下角的像素小坤，随 ZCode 会话的状态切换动作和气泡。

- 开工：沿屏幕底部巡逻
- 收工：跳起来提醒，并播放「你干嘛~哎哟」
- 等你审阅权限：优先提示
- 工具出错：闪一下"出错了"
- 闲时：张望、打瞌睡；可以拖动、单击撸它、右键换形象 / 调大小 / 静音

多个 ZCode 会话并行时，每个会话一台独立状态机再聚合显示：A 任务完成会提醒你"（B 还在继续）"。

## 环境要求

- Windows 10 / 11
- Python 3.10+，带 tkinter（官方安装包默认包含），且 `python` 在 PATH 上
- 运行时只用标准库；只有导入自定义皮肤时需要 [Pillow](https://pypi.org/project/Pillow/)

## 安装

1. ZCode → **插件市场 → 添加 → 添加插件市场**，粘贴本仓库地址：`https://github.com/weiconghe/ikun-pet`
2. 在 **个人 → ikun-pet** 里找到 **ikun 桌宠**，点 **安装**
3. 新建一个任务：桌宠窗口会自动出现在屏幕右下角

钩子在任务启动时加载，安装前已开着的任务不会触发。想暂时不用：在 **设置 → 插件** 里停用本插件即可，它不往任何全局配置里写东西。

更新：插件市场页面的齿轮 → **市场源** → 刷新本市场，再到插件详情点 **更新**。

## 工作原理

```
ZCode 会话 ──5 个钩子──▶ pet_hook.py ──追加一行 JSON──▶ ~/.zcode/pet/events.jsonl
                                                             │ 桌宠每 500ms 增量读取
                                            pet.py：tkinter 透明置顶窗 + 每会话状态机 + 多会话聚合
                                                             │
                                               精灵图逐帧播放 + 头顶气泡
```

| ZCode 事件 | 桌宠表现 |
| --- | --- |
| `SessionStart` | 拉起桌宠进程（已在运行则跳过），挥手"上线" |
| `UserPromptSubmit` | 沿屏幕底部巡逻，气泡点名在跑的任务 |
| `Stop` | 跳跃 +「你干嘛~哎哟」；还有别的任务在跑则提示"（X 还在继续）" |
| `PermissionRequest` | "等你审阅" + 提示音，优先展示 |
| `PostToolUseFailure` | "有个工具出错了"，闪完继续巡逻 |

事件文件只有事件名、时间戳、会话 id、项目目录名，不含任何代码内容。会话 15 分钟没有事件视为已中断，全部空闲 5 分钟后入睡。

## 数据位置

已安装的插件是一份缓存副本，更新时会被替换，所以可写数据都在用户目录：

```
~/.zcode/pet/
  events.jsonl     钩子追加的事件
  heartbeat        桌宠存活心跳
  settings.json    大小、静音、巡逻开关、窗口位置
  current.txt      当前形象
  pets/<id>/       你自己导入或下载的皮肤
  pet_error.log    运行中出错的记录（正常时没有这个文件）
```

内置皮肤随插件分发，在插件的 `pets/<id>/` 下，只读。同名时用户目录里的优先。

## 换形象 / 自定义皮肤

右键桌宠 → **换形象** 可在已安装的皮肤间切换。开箱默认是坤坤。

皮肤是 codex-pets 图集契约的精灵图：8 列，每格 192×208，行依次为 待机 / 向右跑 / 向左跑 / 挥手 / 跳跃 / 出错 / 等待 / 干活 / 思考（9 行 57 帧；多出"向右张望 / 向左张望"两行的 11 行版本也支持）。

在插件目录（源码的 `plugins/ikun-pet/`）下运行：

```bat
python pet.py --list                                       :: 浏览 codex-pets.net 社区皮肤
python pet.py --download <id>                              :: 下载并设为当前形象
python pet.py --import 精灵图.webp --id mypet --name 我的宠物  :: 导入本地精灵图
```

皮肤目录下放一个 `done.mp3`，收工时就会用它代替系统提示音。

不装插件也能手动跑：双击 `plugins/ikun-pet/start_pet.bat`（这样没有联动）。

## 天气卡片

右键桌宠 → **查询天气**，坤坤头顶会显示天气卡片：城市、天气图标、气温、天气短语、体感、湿度、风速和观测时刻，12 秒后自动消失。

- 数据来自 [UApiPro](https://uapis.cn/docs/api-reference/get-misc-weather)，免 key，按 IP 自动定位。
- 只有点「查询天气」才会联网；不点不发请求。
- 查不到时显示"暂时查不到天气"。
- 成功结果在内存里缓存 10 分钟，期间再点不会重复请求。

## 致谢与素材声明

- 代码改编自 [CNJackyYe/zcode-pet](https://github.com/CNJackyYe/zcode-pet)（MIT）。
- 坤坤精灵图与语音来自 [liyupi/dsh-kun-like-pet](https://github.com/liyupi/dsh-kun-like-pet)：粉丝二创像素形象；语音为网络公开的二创梗片段（含公众人物声音）。版权归原作者所有，**仅供个人学习交流使用，请勿商用**。若您是权利人且不希望相关内容被展示，请联系删除。
- 其余内置皮肤来自 [codex-pets.net](https://codex-pets.net) 社区。

## License

代码以 [MIT](LICENSE) 开源；素材仅限个人学习交流，见上一节。
