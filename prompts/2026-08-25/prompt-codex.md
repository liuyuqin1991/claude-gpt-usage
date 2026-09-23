# 2026-08-25 Codex 我的提问

> 共 45 条；仅本人在聊天框提交的内容，不含 AI 回答，单条超 500 字截断。

## 1. 09:09

必修1先不管，这个还得跟后端讨论，必修2这个基于 GLTF 动画 channel 的 node index 建立对象级映射  ，相较于现在的节点名称映射，会麻烦很多吗？还是差不多的代码修改量？

## 2. 09:27

你重新codereview一下hmi-graphic代码库的changes改动&#x20;

## 3. 09:31

静态模型原点修正  目前的代码逻辑 在什么条件下会执行

## 4. 09:37

你能帮我试一下，

curl [https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1](https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1) -H "Authorization: Bearer sk-sp-H.DIXHPH.6pxI.MEYCIQCsAn4qNSV9ZikuodwNTTaPPlc4FWQFiuutnHYekvM0QgIhAPBd\_doz4LLYkS3UeMruP1Z0MDXvwoucwcVg6egAVNWn" -H "Content-Type: application/json" -d '{"model":"qwen3.8-max","messages": [{"role":"user","content":"hi"}]}'

## 5. 09:39

我是直接复制的这个URL，为什么还要加/chat/completions

## 6. 09:40

那我想在workbuddy这样的智能体里用这个大模型，是不是也要带chat/completions

## 7. 09:46

针对这次changes，我写的commit是：fix(hmi): 修复3D重复关键帧动画相互影响问题，修复模型压缩预览反复导致白屏问题，优化压缩弹窗关闭行为、优化变换输入控件、隐藏材质面板、移除世界/局部切换按钮，优化导入模型提示、优化模型原点。还有没有要添加的

## 8. 09:50

configuration-design/src/browser/componnent/threed-design/components/modals/ModelPreviewRenderer.tsx 我看这个文件，加了很多reloadToken 相关逻辑，这都是为了防白屏吗？

## 9. 09:52

也就是这些代码都是必须的？

## 10. 09:55

`forceContextLoss`() 这是啥意思？你说的去掉，是只去掉这一句代码吗？

## 11. 09:57

保留吧，把注释加上

## 12. 09:59

把extensions\hmi-graphic\configuration-design\src\browser\componnent\threed-design\core\animation-clip-utils.ts 这个util文件移至extensions\hmi-graphic\configuration-design\src\browser\componnent\threed-design\utils 文件夹里，并同步相关的依赖路径

## 13. 10:02

你查一下，configuration-design/src/browser/componnent/threed-design/core/index.ts 这个需要保留animation-clip-utils吗？

## 14. 10:04

删除

## 15. 10:05

我刚才用qwn跑，就这个预检，跑D:\workspacebyself\数学6年级\数学6年级.pdf

## 16. 10:05

我刚才用qwen，跑D:\workspacebyself\数学6年级\数学6年级.pdf ,就这个预检步骤，就跑了快300万token，为什么要这么高

## 17. 10:07

也就是说，不管我后面补充，只校对第几单元，或者第几页到第几页，都要跑完这本书的预检吗？

## 18. 10:41

刚预检完成，这才是总预检token，怎么要这么多啊

## 19. 10:42

然后它返回的预检明细，在桌面1.md

## 20. 11:09

你改一下skill.md，当被要求不校对全书，而是校对某部分内容，比如某个单元，第几页到第几页这种时，流程 0.适用性预检 改为 先将pdf拆分，拆分的pdf只包含要校对的内容页，然后再只针对拆分的dpf进行**适用性预检 而不是 去做全书适用性预检**

## 21. 13:40

你看一下，这是豆包给我的一个 优化，说专门针对 qwen3.7 plus的，豆包说这个大模型，有专门对国内中小学 PDF、分式、方格几何做过训练优化 。你什么意见？

## 22. 13:45

它只是个免费版的豆包，输出的这段话也会有比较好的地方？吸收截图中关于视觉读图、禁止脑补、逐项 MUSTZOOM、固定 JSON 的部分  ，这些你为什么没想出来？这种感觉就像一个倒数第一名比你正数第一名还能想出好办法，你再认真对比现有的skill.md文档和脚本，仔细分析它说的，给出意见

## 23. 13:48

行，那你改吧

## 24. 13:54

这个skill也太长了吧，我自己都看懵了，大模型能看得懂并且还能认真执行？这么长的skill确定可以吗？

## 25. 14:13

你结合桌面1.md文档里的意见（cc给出的优化意见），截图的意见（豆包）和你刚刚提出的意见，综合后对这个skill进行优化

## 26. 14:17

今天领导安排了一个新任务，关于运行态webgui代码库，说后面想去掉antd这个基础组件库，太大太臃肿，下位机未来想在1g内存里运行，内存吃紧，让我来研究如何写原生组件库来代替antd，让我参考extensions\webgui-diagnostic\webgui\src\components\libs 这个文件夹里目前已有的原生组件库，特别是fs-table，我对这块一点不熟，刚入职  。我希望你重新仔细分析webgui运行态代码库，给出webgui的瘦身优化方案清单，清单里的项说明有多大收益，多大代价。再回答我：领导说的antd改原生基础组件这项有多大收益？因为把antd换成纯原生基础组件库，我感觉没省多少内存，而且这相当于造很多轮子，额外会有很大的开发量，后期升级与维护的成本也很大。&#x20;

## 27. 14:19

还有一点，你跟cc都是偏代码的，这个skill不是纯代码脚本的技能，还有pdf识别的流程，不要忽略它，这很重要，如果识别不好，后面再怎么计算也是错的

## 28. 15:24

我有个疑惑，使用这个skill去识别pdf，比如D:\workspacebyself\数学6年级\数学6年级.pdf 中的第15页，你是怎么识别这页中除文字外的分数和图片内容的

## 29. 15:33

几个疑问：1. 渲染整页和局部放大图，具体放大哪些图，是什么机制来判断的？2. 整页图和上下半页是程序写明截取的吗？我刚看到页面里有个图片刚好在中间，你截取上下半页图时，这个图片恰好被截断了，这种要怎么处理？3. 所有分数都是靠脚本识别的？准确率高吗？我还看到这页有很多正方形，这又怎么识别的？4. 识图完毕后，喂给后续流程的产出都是什么？

## 30. 17:10

你看一下桌面1.md，这是我跟qwen的QA，我想问下你在用这个skill去识别PDF的时候，是不是也是按它说的，先调用你的VL模型做这些事？

## 31. 17:13

也就是你本身就具有VL的能力，你是识图+计算 一起干了？

## 32. 18:07

你看一下桌面1.md，这是我跟qwen的QA，我想问下它列举的方法，是说这可以用程序实现的，也就是分别调用两个大模型的api，这种程序是需要写python程序吗？

## 33. 18:10

等下，如果都要使用python程序，那出版社编辑要怎么方便使用？以前都是通过聊天框或者workbuddy这类来问问题或者执行skill，现在直接换成python程序，技术门槛有点高了

## 34. 18:16

哦，也就是说，类似于我在scripts\xxx.py里写代码，然后py文件里直接就采用api的形式调用两个大模型？

## 35. 18:19

那我假如在workbuddy里使用这个skill，大模型选择qwen3.7？也就是后面做推理的模型，那我vl大模型的token怎么配置？

## 36. 18:21

那这样识别和推理分离，我是不是可以使用qwen-vl + deepseek 纯文本的那个模型啊

## 37. 18:25

那你帮我粗略估算一下，比起我之前使用的qwen3.8-max，如果我使用qwen3-vl-flash + **deepseek-v4-pro**  ，价格会便宜百分之多少

## 38. 19:23

你开始写新的skill吧，输出到桌面的skill\_v2文件夹里，截图就是大概的需求，这个新skill的description保持和老skill一样，流程改成双模型模式，将视觉处理模型改成qwen3-vl-flash，将推理模型改成deepseek-v4-pro，融合目前skill在准确性和防漏检的经验和能力进行新skill的开发，新skill要能安装到workbuddy上，并且以deepseek-v4-pro模型进行对话，关于qwen3-vl-flash 的api url和key，我用md文件形式放到当前文件夹下，或者你有什么更好的方式也可以提出来

## 39. 19:44

你怎么不做了？`review_results.json` 到完整 `checklist.json` 的自动映射；  双模型结果通过 `gate_check.py` 后自动生成批注版 PDF；  这两项

## 40. 19:46

你如果说需要我 填写玩key 和 url 进行测试再做也可以

## 41. 20:04

`config.md` 我已经放到桌面了，你可以把引用改一下  我有个疑问，我在workbuddy上，是直接选择deepseek-v4-pro 模型提问的，我已经在workbuddy上配好了deepseek-v4-pro，还需要再config.md里加上deepseek-v4-pro的配置吗？

## 42. 20:10

你现在能不能先测试一下，只跑一下D:\workspacebyself\数学6年级\数学6年级.pdf的第一页（第一单元 的 2个课时）测试一下

## 43. 20:15

DeepSeek 不要设置默认上限

## 44. 20:21

我在网站上看到有调用，扣我钱了，应该是通了的

## 45. 20:26

你继续生成呀，我需要的是能完成整个闭环，最终输出批注版PDF和一份报告

