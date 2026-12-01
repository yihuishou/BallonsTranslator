# FLUX.2-klein 去字修复链路与 9B 升级评估

> 本文梳理 BallonsTranslator 当前「去字修复」阶段实际使用的模型、显存优化手段，以及把它换成 FLUX.2-klein-9B 的可行性、卡点与代价。结论来自本仓库代码与 BFL / Unsloth 公开模型规格两部分，代码位置见文末索引。**本机 `data/models` 中没有该模型文件，文中未做实机验证的部分已单独标注。**

---

## 1. 结论摘要

- 去字修复是**本地推理**，不是云端 API：FLUX.2-klein-4B 的 Q4_K_M GGUF 权重 + 仓库自带的定制 inpainting 管线。
- 省显存的关键不是量化，而是**预计算提示词嵌入** `flux2_inpaint_prompt.safetensors`：把文本编码器的输出冻成一个 15.7 MB 的张量，运行时连 Qwen3-4B 编码器都不实例化。
- **9B 不能直接替换 4B。** 两者的联合注意力维度不同（7680 vs 12288），现有嵌入文件对 9B 无效，必须用 Qwen3-8B 重新编码一次。
- 9B 已实现为独立修复器 `flux2-klein-9b`：权重可取（unsloth 公开），配置由 4B 模板派生（BFL 的 9B 仓库是 gated），嵌入由 `scripts/make_flux2_inpaint_embeds.py --model 9b` 一次性生成。启用步骤见第 6 节。
- 即便补齐嵌入，9B 的收益也集中在**复杂背景、大面积消除**这类场景；对白底气泡收益很小，且 9B 是**非商业许可**。
- 优先级建议：先把 `max_resolution` 从 1024 提到 1536/2048，这是当前擦除区域发软的主因，代价为零。

---

## 2. 当前链路：用了什么

| 组件 | 实际来源 | 说明 |
|---|---|---|
| 主模型 | `black-forest-labs/FLUX.2-klein-4B` | 4B 参数，5 double + 20 single block，hidden 3072 |
| 权重 | `unsloth/FLUX.2-klein-4B-GGUF` 的 **Q4_K_M** | 通过 `Flux2Transformer2DModel.from_single_file` + `GGUFQuantizationConfig` 加载，反量化到 bf16 参与计算 |
| VAE | 同仓库的 FLUX.2 VAE（`AutoencoderKLFlux2`） | 32 通道 latent，2×2 patch → `in_channels=128` |
| 文本编码器 | **不加载** | `text_encoder=None, tokenizer=None`，改读预计算嵌入 |
| 调度器 / 管线 | `Flux2KleinInpaintPipeline` | 从 diffusers 的 flux2 管线复制并改造，`guidance_scale=1`，蒸馏步进 |

推理参数（当前 `config.json`）：

```
model: 4b-Q4_K_M
max_resolution: 1024      # 整页最长边先缩到这个尺寸
step: 8                   # 官方蒸馏步数是 4
device: cuda
inpaint_by_block: False   # 整页一次前向，不逐气泡切
```

工作方式是最常规的 latent inpainting：

1. 原图经 VAE 编码成 latent，取 `argmax` 采样后做 patchify；
2. mask 双线性插值到 latent 网格（`prepare_mask_latents`）；
3. 每一步去噪后，用 `(1 - mask) * 原图 latent + mask * 当前 latent` 混回去，保证掩膜外不发散；
4. VAE 解码回像素，再按原 mask **逐像素回贴原图**，掩膜外严格等于输入。

由于 `max_resolution` 作用在**整页**上，一张 1440×2048 的页会先缩到 720×1024 再修复，结果放大回原尺寸——这是修复区域偏软的直接原因，与模型尺寸无关。

---

## 3. `flux2_inpaint_prompt.safetensors` 是怎么来的

它是「一次编码、永久复用」的产物，生成逻辑就是 `_get_qwen3_prompt_embeds`：

1. 取一个**固定提示词字符串**（内容由作者选定，代码中不含原文）；
2. 套 Qwen3 chat 模板：`{"role": "user", "content": prompt}`，`add_generation_prompt=True`、`enable_thinking=False`；
3. 分词 `padding="max_length", max_length=512`，序列长度恒为 512，不足补 pad；
4. 跑 Qwen3-4B 前向，取第 **9、18、27** 层 hidden states（每层 2560 维）；
5. 堆叠后 permute + reshape，得到 `(1, 512, 7680)`；
6. safetensors 存成 key 为 `prompt_embeds` 的 bf16 张量。

512 × 7680 × 4 字节 ≈ **15.7 MB**（实测文件为 fp32，加载时转 bf16），文件里只有这一个张量。同仓库还有一个 `flux2_prompt_textremoval.safetensors`，同样 7680 维，是另一条提示词的快照——两者都不是 9B 可用的。

### 为什么能省掉编码器

- `encode_prompt` 中只有 `prompt_embeds is None` 才会调用编码器；
- 模块加载时直接传入 `text_encoder=None, tokenizer=None`，`_inpaint` 只传 `prompt_embeds`。

所以 Qwen3-4B（bf16 约 7.5 GB）和分词器全程不实例化，同时省掉每页一次 512 token 的编码前向。

### 代价

| 代价 | 具体表现 |
|---|---|
| 提示词冻结 | 所有页共用同一段 512 token 条件，想改「只擦字、保留网点」这类指向必须重新生成文件 |
| 无负面提示 | 管线是 step-distilled，`guidance_scale=1`，CFG 本来就不生效 |
| 维度锁死在 4B | 7680 = 2560 × 3 层，只对 4B 有效；9B 的 12288 无法复用 |
| 固定长度冗余 | 512 个位置里真正有内容的只有前几十个 token，其余 pad 嵌入仍参与注意力（官方管线本身如此） |

> 这不是「压缩过的文本编码器」，而是**某个特定提示词的输出快照**——无法从它推出任何其他提示词的结果。

---

## 4. 换成 9B（unsloth / FLUX.2-klein-9B-GGUF Q6_K）

### 4.1 规格对比

| | 4B（当前） | 9B |
|---|---|---|
| transformer 结构 | 5 double + 20 single，hidden 3072 | 8 double + 24 single，hidden 4096 |
| `joint_attention_dim` | **7680** | **12288** |
| 文本编码器 | Qwen3-4B（hidden 2560 × 3 层） | Qwen3-8B（hidden 4096 × 3 层） |
| 蒸馏步数 | 4 | 4 |
| GGUF 体积（Q6_K） | — | 7.87 GB |
| 官方显存占用 | 约 8.4 GB | 约 19.6 GB（bf16 满精度） |
| 许可 | Apache 2.0 | **FLUX Non-Commercial License** |

### 4.2 硬性卡点

现有 `flux2_inpaint_prompt.safetensors` 是 **7680 维**，9B 的上下文维度是 **12288**。把它喂给 9B 会在第一次前向直接报维度错误——**必须用 Qwen3-8B 重新编码**，不能靠改路径或改参数绕过。

### 4.3 两条补齐路径

| 方案 | 做法 | 代价 |
|---|---|---|
| 一次性预生成（推荐） | 下载 Qwen3-8B（bf16 约 16 GB），编码同一个固定 prompt，存成 12288 维 safetensors；之后推理仍不加载编码器 | 一次性约 16 GB 下载 + 一次约 16 GB 显存的编码步骤 |
| 运行时带编码器 | 每页推理前在线编码 | 编码器常驻，启动更慢、显存更紧，不划算 |

工程上还要注意：新增模型应做成**独立注册项**（如 `flux2-klein-9b`），而不是在同一个模块的 `model` 下拉里加选项。原因是 `download_file_list` 是按模块静态解析的，同一个模块里放两种权重会让每个 4B 用户被迫多下 8 GB。

### 4.4 效果预期

- **会更强**：9B 是 BFL 这一代的旗舰小模型，官方定位是匹配或超过 5 倍参数量的模型；Q6_K 的权重精度也远高于当前 Q4_K_M。
- **但收益不均匀**：白底气泡、纯色背景的文字擦除 4B 已足够；网点、渐变、发丝、透视背景、大面积覆盖才是 9B 拉开差距的地方。
- **速度基本抵消**：9B 跑 4 步 vs 4B 跑 8 步，单页计算量接近，未必更慢。
- **许可限制**：9B 全系 FLUX 非商业许可，4B 是 Apache 2.0。自用无碍，涉及商用或对外发布需注意。

---

## 5. 建议的落地顺序

1. **先调分辨率**：把 `max_resolution` 从 1024 提到 1536，观察擦除处是否还发软。4B 的 Q4 权重仅约 2.4 GB，显存余量充足，这一步零下载、零风险。
2. **仍不足再上 9B**：若确认是大面积复杂背景的结构补全不足，再按 4.3 的方案一次性生成 12288 维嵌入，并把模型做成独立模块。
3. **商用场景留在 4B**：许可差异是硬约束，不是质量问题。

---

## 6. 9B 的落地状态与启用步骤

代码已就位：修复器选择器里多了 **`flux2-klein-9b`**（Q6_K，默认 `step=4`、`max_resolution=1024`）。默认值仍是 4B，未选择该模块时行为完全不变。

### 6.1 首次启用只有两步

```bash
# 1) 一次性生成 12288 维提示词嵌入（会下载 Qwen3-8B，约 16 GB）
python scripts/make_flux2_inpaint_embeds.py --model 9b

# 2) 在「模块管理 / 修复器」里选 flux2-klein-9b，然后正常运行流水线
```

第 1 步的脚本从 `config/config.json` 的 `mirrors.huggingface` 读取镜像地址并写入 `HF_ENDPOINT`，所以走 `hf-mirror.com`。生成的 `data/models/flux2_inpaint_prompt_9b.safetensors` 约 12.6 MB，此后编码器可以从磁盘删掉。

第 2 步首次运行会自动下载约 7.9 GB 的 GGUF 权重、调度器配置、共享 VAE，以及用于派生 9B 配置的 4B 模板（1.3 KB）。

### 6.2 三个已在代码里固化的假设

| 假设 | 依据 | 风险 |
|---|---|---|
| 9B 的 transformer 配置 = 4B 配置 + 4 个字段 | 4B 公开配置的键集与 GGUF 张量形状一致（hidden 4096、heads 32、head_dim 128、joint 12288） | 低。运行时会落到 `data/models/flux-2-klein-9b/transformer/config.json`，文件存在则不再派生，可直接手改覆盖 |
| 调度器沿用 4B 的 `scheduler_config.json` | 同为 FlowMatchEulerDiscrete + 动态 shift，5 步蒸馏 | 中低。若出图偏灰/过锐，优先怀疑这里 |
| 嵌入取第 9/18/27 层 | diffusers 的 FLUX.2 管线默认 tap，4B/9B 共用同一实现 | 低但**不会报错**：取错层维度仍是 12288，只会静默变差，首次务必人工看一张图 |

### 6.3 本机尚未验证的部分

当前环境只有 `torch` / `transformers` / `safetensors`，`diffusers`、`gguf`、`accelerate` 都未安装（4B 修复器同样没跑过）。首次选用该修复器时，模块依赖机制会自动安装这几个包；上述假设与出图效果均未在本机实测。

---

## 7. 代码位置索引

| 主题 | 位置 |
|---|---|
| 4B 修复器注册与参数 | `ballontranslator/modules/inpaint/inpaint_default.py:378-415` |
| 下载清单（含嵌入文件） | `ballontranslator/modules/inpaint/inpaint_default.py:418-450` |
| 模型加载 | `ballontranslator/modules/inpaint/inpaint_default.py:457-484` |
| 整页缩放与掩膜回贴 | `ballontranslator/modules/inpaint/inpaint_default.py:486-518` |
| 管线初始化 | `ballontranslator/modules/inpaint/flux_inpaint_pipeline.py:198-224` |
| 提示词编码（嵌入生成逻辑） | `ballontranslator/modules/inpaint/flux_inpaint_pipeline.py:227-281` |
| `encode_prompt` 的嵌入短路分支 | `ballontranslator/modules/inpaint/flux_inpaint_pipeline.py:395-427` |
| mask 插值到 latent 网格 | `ballontranslator/modules/inpaint/flux_inpaint_pipeline.py:581-612` |
| 每步 latent 混合 | `ballontranslator/modules/inpaint/flux_inpaint_pipeline.py:852` |
| 模块文件下载机制（按模块静态解析） | `ballontranslator/modules/prepare_local_files.py:77-113` |
| 9B 修复器注册与参数 | `ballontranslator/modules/inpaint/inpaint_default.py:550-628` |
| 9B 配置派生（4B 模板 + 4 字段） | `ballontranslator/modules/inpaint/inpaint_default.py:630-651` |
| 9B 模型加载与嵌入校验 | `ballontranslator/modules/inpaint/inpaint_default.py:653-694` |
| 嵌入生成脚本 | `scripts/make_flux2_inpaint_embeds.py` |
| 当前修复器配置 | `config/config.json` → `module.inpainter` / `module.inpainter_params."flux2-klein"` |
