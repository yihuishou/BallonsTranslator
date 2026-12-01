# 内嵌 Python 运行时与 pip 库集成：实现方法与复用指南

> 本文从 BallonsTranslator 项目中提炼「随应用分发 Python 运行时 + 运行时按需用 pip 安装第三方库」这一套机制的**实现细节**，供其他项目复用。所有结论均来自当前仓库代码，文末给出代码位置索引，便于核对。项目专属的环境改造方案见 [windows_portable_runtime.md](windows_portable_runtime.md)，本文不重复其验证记录。

---

## 1. 适用场景与不适用场景

一套把 Python 解释器、包管理器和业务代码放在一起分发，并在运行时补齐依赖的方案，适合：

- **面向终端用户的桌面应用**：用户不会自己装 Python / 配虚拟环境，希望解压即用、双击启动。
- **依赖体积大且高度可选**：核心库随包携带，重型库（torch、OCR、翻译后端等）只在用户选用对应功能时才安装。
- **多平台分发**：Windows 用「内嵌式（embeddable）Python」，macOS/Linux 用脚本创建的 `venv`，上层安装逻辑共用。
- **需要面向国内网络自动选源**：首次启动根据系统语言/时区自动写入 PyPI/HuggingFace 镜像。

不适用场景（勿强行套用）：

- 已冻结为单文件可执行（`PyInstaller` 等）的应用：`core_requirements` 依据 `sys.frozen` 直接跳过自检与安装（`utils/core_requirements.py:230`）。
- 严格离线、禁止任何联网安装的环境：本方案默认联网；离线需自行预置 wheel 与 `--find-links`。
- 要求环境完全不可变、零运行时写入：本方案会在 `site-packages`、`config.json`、`data/models` 等处写入。

---

## 2. 整体架构

方案分成五层，自下而上职责单一。核心设计思想是：**安装命令的生成与执行、依赖检测、镜像选择、用户交互、模块加载解耦**，从而让同一套安装内核既服务于启动自检，也服务于 UI 里的按需安装。

```
┌──────────────────────────────────────────────────────────────┐
│ 启动层   launch_win.bat / launch.sh / scripts/install.*      │  ← 定位解释器、装 pip/uv、设 PATH
│          launch.py   启动自检、环境隔离、chdir                │
├──────────────────────────────────────────────────────────────┤
│ 检测层   core_requirements.py   核心库自检 + 自修复           │
│          prepare_local_files.py 模块级依赖 + 模型文件检查      │
│          lazy_registry.py       不导入模块即可拿到 dependencies│
├──────────────────────────────────────────────────────────────┤
│ 决策层   py_package_manager.py  依赖判定、torch GPU 选源、     │
│          torch_install_helper.py 约束文件、命令拆分            │
│          network_mirrors.py     镜像选择、INDEX_URL/FIND_LINKS │
├──────────────────────────────────────────────────────────────┤
│ 执行层   package_installer.py   backend 解析、命令构造、      │
│                                 子进程执行、进度流解析        │
├──────────────────────────────────────────────────────────────┤
│ 交互层   ui/package_manager.py（工厂）                        │
│          ui/packageinstall_thread.py（后台线程）              │
│          ui/module_manager.py（批量安装编排 + 重试）           │
│          ui/torch_install_dialog.py / configpanel.py          │
└──────────────────────────────────────────────────────────────┘
```

数据流（以「用户勾选一个需要 torch 的 OCR 模块」为例）：

1. 模块注册表用 AST 静态扫描拿到该模块的 `dependencies`（不导入模块本体）。
2. 检测层比较依赖与当前环境，得出缺失包列表。
3. 决策层把 `torch` 改写为带 CUDA 版本、wheel 源的特定安装请求，并拆成「torch 族」与「其他包」两组。
4. 交互层弹窗确认（含命令预览），后台线程调用执行层真正安装。
5. 安装成功后回到检测层导入模块、加载模型；失败则按需重试或报错。

---

## 3. 关键文件与依赖

### 3.1 关键文件清单

| 文件 | 职责 | 复用价值 |
| --- | --- | --- |
| `scripts/install.ps1` / `install.sh` | 一键安装：下载 embeddable Python、改 `.pth`、装 pip/uv；或建 venv | 运行时制备脚本模板 |
| `launch_win.bat` / `launch.sh` | 按固定目录名定位解释器、设置 PATH、pip 自举、启动应用 | 启动器模板 |
| `ballontranslator/launch.py` | 启动参数、用户级 site 隔离、MSVC DLL 预载、核心依赖自检与重启 | 启动期治理逻辑 |
| `utils/core_requirements.py` | 核心库导入探针 + 元数据检测 + 失败自修复 | 自检/自修复机制 |
| `utils/package_installer.py` | 安装后端抽象、命令构造、子进程执行、进度解析 | **安装内核，最值得复用** |
| `utils/py_package_manager.py` | 依赖判定、包名→导入名映射、约束文件、torch 请求拆分 | 依赖决策层 |
| `utils/torch_install_helper.py` | GPU 探测、torch 版本/源画像、nvidia-smi/xpu-smi 解析 | 重型库按需选源范例 |
| `utils/network_mirrors.py` | 首次启动镜像自动写入、INDEX_URL/FIND_LINKS 注入 | 国内网络适配 |
| `modules/lazy_registry.py` | AST 静态提取 `dependencies`/`params`，`SafeEval` 求值 | 不导入即可读依赖元数据 |
| `modules/prepare_local_files.py` | 模块级依赖检查、模型文件下载校验、`MissingDependency` | 模块加载前把关 |
| `ui/package_manager.py` | 从持久化配置构造 `PyPackageManager` 的工厂 | 配置注入边界 |
| `ui/packageinstall_thread.py` | `QThread` 后台安装线程 + 进度信号 | 非阻塞安装 |
| `ui/module_manager.py` | 批量检测/安装编排、重试集合、无头降级 | 交互编排 |
| `ui/torch_install_dialog.py` / `configpanel.py` | torch 安装确认、状态展示、配置开关 | UI 层参考 |
| `utils/config.py` | `PackageManagerConfig`、`NetworkMirrorsConfig` 数据类 | 配置参数定义 |
| `requirements.txt` / `pyproject.toml` | 核心依赖清单（含环境标记）、Python 版本约束 | 依赖声明 |

### 3.2 运行/构建依赖

- **Python 版本窗口**：`pyproject.toml` 声明 `requires-python = ">=3.8,<3.13"`；Windows 内嵌包用 `3.12.10`（`scripts/install.ps1`），macOS/Linux 的 `venv` 用 `3.12`（`scripts/install.sh`）。
- **Qt 绑定**：`qtpy` 抽象层；`requirements.txt` 按 Python 版本选 PyQt6（>3.8）或 PyQt5（<=3.8）；另有 PySide 兜底（`launch.py` 的 `QT_APIS`）。
- **安装后端**：pip 必备；uv 可选（内嵌包随包携带 `uv.exe`，脚本会下载）；`conda-pip` 为 conda 环境预留。
- **pip 自举**：Windows 用 `get-pip.py`（`install.ps1`）；`launch_win.bat` 里还有基于 `PIP_INSTALLER_LOCATION` 环境变量的兜底自举。
- **标准库即可**：安装内核只依赖 `subprocess / shutil / importlib / packaging` 等；`packaging` 用于解析 requirement 与 marker，属核心库之一。

---

## 4. 初始化与调用流程

### 4.1 解释器制备（安装阶段）

Windows（`scripts/install.ps1`）：

1. 下载 `python-<ver>-embed-amd64.zip` 解压到项目根下的 `ballontrans_pylibs_win`。
2. 修改 `pythonXX._pth`：把 `#import site` 改为 `import site`，并在 `.` 之后加 `..`（使项目根进入 `sys.path`）。这一步是 embeddable Python 能加载业务包与 `site-packages` 的关键。
3. 用 `get-pip.py` 安装 pip。
4. 下载 `uv.exe` 放进同一目录。
5. 启动 `launch_win.bat`。

macOS/Linux（`scripts/install.sh`）：下载源码 → `uv venv --python 3.12 .venv` → `launch.sh`。

### 4.2 启动器约定

`launch_win.bat`：

- 若存在旧的 `python\` 目录且新目录不存在，先重命名迁移。
- `set PATH=ballontrans_pylibs_win;ballontrans_pylibs_win\Scripts;%PATH%`，`set PYTHON=python.exe` —— **只按固定目录名找解释器**。
- 依次探测 `python -c ""`、`python -m pip --help`；pip 缺失时用 `PIP_INSTALLER_LOCATION` 兜底安装。
- 最终 `%PYTHON% -m ballontranslator %*`；失败时把 `tmp/stdout.txt`、`tmp/stderr.txt` 打出来。

`launch.sh`：

- 优先用 `.venv/bin/python`，否则回退 `python`/`python3`；若用的是 venv 解释器则先 `source activate`，保证子进程环境与手动激活一致。
- `exec "$PYTHON" -m ballontranslator "$@"`。

### 4.3 应用启动（launch.py main）

按顺序执行，顺序本身是正确性约束：

1. 读调试/Qt API 环境变量，`os.chdir(APP_DIR)`（`APP_DIR = shared.PROGRAM_PATH`）。
2. 打印 `sys.executable` 与版本（排障入口）。
3. 非 `--system_hf_cache` 时把 `HF_HOME` 指向项目内 `data/models`。
4. `preload_msvc_runtime()`：**在任何 qtpy/PyQt6 导入之前**用 `ctypes.CDLL` 预载 `vcruntime140.dll`、`msvcp140.dll`、`vcruntime140_1.dll`，避免 PyQt6 注册自带 Qt bin 目录后，让 PyTorch 误加载旧版 `msvcp140.dll`。
5. 日志初始化、资源文件迁移、`auto_fill_network_mirrors()`（首次启动写镜像配置）。
6. `ensure_core_requirements(APP_DIR, env=core_requirements_env(config_path))`：返回 `True` 表示装了东西，则 `restart()` 用 `os.execv` 重启进程（原生模块被破坏时必须重启）。
7. 之后才加载完整配置、创建 `QApplication`、字体/翻译器初始化、构造主窗口。

`disable_bundled_windows_user_site()` 在模块导入阶段即执行：仅当 `sys.executable` 的父目录名恰为 `ballontrans_pylibs_win` 时，设置 `PYTHONNOUSERSITE=1`、从 `sys.path` 剔除用户级 site-packages、并令 `site.ENABLE_USER_SITE = False`。**目录名是该隔离逻辑的开关，改名即失效。**

### 4.4 核心依赖自检与自修复（core_requirements.py）

`ensure_core_requirements()` 的两阶段检测，顺序刻意设计：

1. **先查元数据**：`check_core_requirements_file()` 用 `packaging.Requirement` 解析 `requirements.txt`，过滤 marker 不适用的行，再交给 `PyPackageManager.missing_requirements()` 比对已安装发行版元数据。这样像 numpy/cv2 的版本修复会在其扩展模块被加载前完成。
2. **后查导入探针**：`check_core_imports()` 对 `CORE_IMPORT_PROBES` 做 `importlib.import_module` 并校验关键属性（如 `cv2.cvtColor`、`httpx.AsyncClient`、`qtpy.QtCore.Qt`）；平台探针追加 Windows 的 `win32api/win32con/win32gui`、macOS 的 `objc/Cocoa/Quartz`。
3. 任一阶段失败 → `_install_core_requirements_for_failures()`：
   - Windows 下若是 `pywin32`/`win32*` 探针失败，用 `--force-reinstall` 单独重装 `pywin32`（元数据可能残留但 DLL 不完整）。
   - 否则用 `package_installer.install(requirements_file=...)` 安装整个 `requirements.txt`。
   - 安装后 `_drop_probe_modules()` 从 `sys.modules` 清除已加载的探针模块并 `invalidate_caches()`；调用方随后重启进程。

### 4.5 模块按需加载链（UI 侧）

```
用户选择模块
  → ModuleThread._set_module()
  → _prepare_module_class()
       → ensure_module_files(spec)          # 先查依赖与模型文件
            → _missing_module_requirements() # PyPackageManager.missing_requirements
            → 缺失则抛 MissingDependency(requirements=[...])
       → resolve_module()                   # 第一次真正 import 模块
       → 实例化 → load_model()
  → 捕获 MissingDependency / ModuleNotFoundError
       → _missing_requirements_from_exception() 把 import 名反查成 requirement
       → 弹窗或自动安装 → PackageInstallThread → 安装成功后再 _set_module()
```

批量场景（`prepareSelectedModules` / RUN 前准备）走 `ModuleManager._prepare_modules_then()`：

- `collect_missing_module_requirements()` 汇总所有待选模块的缺失依赖；
- `_handle_batch_missing_packages()`：若配置了自动安装则直接装；无头模式只记日志并回调失败；否则弹窗（含 `preview_command()` 的命令预览）询问，并允许勾选「不再询问」；
- `_install_batch_missing_packages()` 把需求交给 `PackageInstallThread`，安装完成回调 `on_batch_package_install_finished()` 再继续准备队列；
- `_package_install_retried` 集合防止同一批需求无限重试。

---

## 5. pip 包安装 / 加载机制

### 5.1 安装内核（package_installer.py）

这是最值得整体搬走的部分。

**后端解析** `resolve_backend(backend, env, python_executable)`：

- 显式值须在 `('auto','pip','uv','conda-pip')` 内，否则回退 `auto`。
- `auto` 时：找到 uv 就用 `uv`，否则用 `pip`。
- 找 uv 的顺序：`env['PATH']` 里 `shutil.which('uv')` → 解释器同目录下的 `uv.exe/.cmd/.bat/uv`。**同目录查找是为内嵌运行时准备的。**

**命令构造** `build_install_command()`（全部 `shell=False`，避免注入）：

- 需求去重（`dict.fromkeys`）；`requirements_file` 追加 `-r`；`constraint_files` 追加成对的 `-c`。
- `extra_args` 用 `shlex.split` 展开。
- 环境变量驱动源：`INDEX_URL` → `-i`，`FIND_LINKS` → `-f`。
- 三种命令形态：
  - `uv`：`uv pip install --python <exe> ...`
  - `conda-pip`：`conda run -p <prefix> <exe> -m pip install ...`
  - pip（默认）：`<exe> -m pip install ... --prefer-binary --disable-pip-version-check --no-warn-script-location <progress> <find_links> <index> <extra>`
- **进度参数自适应**：`_pip_supports_raw_progress()` 先跑 `python -m pip install --help`，输出同时含 `--progress-bar` 与 `raw` 才用 `--progress-bar raw`，否则用 `off`。注释明确指出：老式便携 Python 自带的 pip 可能只认 `on/off`，探测可避免自举阶段因参数校验失败。结果按 `(exe, PATH, PYTHONPATH)` 缓存。

**执行与进度** `install()`：

- POSIX 且 `stdout.isatty()` 且可导入 `pty` 时走 `_run_with_pty()`（伪终端 + `select`，让 pip 认为在终端里从而输出 raw 进度）；否则 `subprocess.Popen` + 逐字符读取 `stdout`（`stderr=STDOUT`, `text=True`, `encoding='utf-8'`, `errors='replace'`, `bufsize=1`）。Windows 明确不走 PTY。
- `_feed_progress_text()` 按 `\n`/`\r` 或满 200 字符切行，`ANSI_ESCAPE_RE` 去色；`_package_download_progress_payload()` 把 `Downloading ...` 缩短为包名，把 `Progress N of M` 转成 `package_download_progress` 事件（含 `downloaded/total/speed/eta`，速度用 `0.7*旧 + 0.3*瞬时` 平滑）。
- 统一返回 `InstallResult(ok, command, returncode, stdout, stderr, error)`，`command_text` 用 `shlex.join` 便于展示/排障。

### 5.2 依赖判定（py_package_manager.py）

`PyPackageManager` 是安装内核的「大脑」：

- `missing_requirements(reqs)` 对每个需求：解析 marker → `canonicalize_name` → 查导入名 → 同时满足「元数据版本符合 specifier」与「`_import_available` 能找到模块」才算已装。
- `_import_available()` 用 `importlib.util.find_spec`，并额外识别「目录存在但没有 `__init__.py` 的伪命名空间包」——`loader is None` 且 `submodule_search_locations` 下无 `__init__.py/.pyc/.pyd/.so` 时判为损坏。
- 包名→导入名映射分两层：`py_package_manager.py` 内的 `DEFAULT_PACKAGE_IMPORT_NAMES`（核心库）与 `modules/package_import_names.py` 的 `PACKAGE_IMPORT_NAMES`（可选模块），由工厂 `ui/package_manager.py` 合并注入；无映射时退回 `name.replace('-','_')`。

**保护已加载的原生库**：`_runtime_constraint_files()` 把 `RUNTIME_CONSTRAINED_PACKAGES`（numpy、三个 opencv 变体）的**当前已装版本**写成临时 `constraints.txt`（形如 `numpy==1.26.4`），传给安装命令，防止安装其他包时升级已被进程加载、无法热替换的原生模块。设置 `BALLONTRANSLATOR_ALLOW_RUNTIME_PACKAGE_UPGRADE=1` 可关闭该保护。

### 5.3 重型库（torch）按需选源

`torch_install_helper.py` 解决「同一个 `torch` 需求，在不同硬件上要装不同 wheel，且必须换源」的问题：

- 画像：`cu118`（torch==2.7.1 + torchvision==0.22.1，index `download.pytorch.org/whl/cu118`）、`cu128`（torch==2.10.0 + torchvision==0.25.0）、`cpu`、`xpu`。
- 设备探测不导入 torch：`detect_nvidia_gpus()` 调 `nvidia-smi --query-gpu=name,compute_cap`（5 秒超时），算力 < 7.5 用 cu118，否则 cu128；`detect_intel_xpus()` 调 `xpu-smi discovery`（XML/JSON 与文本两种解析）。结果缓存在 `shared.TORCH_INSTALL_PREFERRED_*`。
- 换源：若当前 `INDEX_URL` 是阿里云 PyPI 镜像，则保留它并把 `FIND_LINKS` 设为 `mirrors.aliyun.com/pytorch-wheels/<profile>`；否则把 `INDEX_URL` 换成对应 PyTorch wheel index。
- **强制 pip**：torch 安装请求固定 `backend='pip'`，因为 uv 在解析 PyTorch wheel index 时可能失败。
- **命令拆分**：`_split_torch_family_requirements()` 把 torch/torchvision 与其他包（如 einops）拆成两条命令——PyTorch 的 index 不托管 einops，混在一起会找不到包。
- **先卸载**：`_torch_uninstall_command()` 对已安装且在本次请求中的 torch/torchvision 先执行 `python -m pip uninstall -y`，避免 CUDA 版本切换时残留冲突。UI 文案提示：torch 已被导入时需重启后再装，否则卸载可能失败。
- 只有「裸写、未固定版本、无 marker/extras/url」的 `torch` 才需要弹窗让用户选设备（`needs_torch_install_choice`）。

### 5.4 镜像与网络适配（network_mirrors.py）

- 首次启动（配置文件不存在）且**未检测到系统代理**时，根据系统 locale（如 `zh_CN`、`*_CN`、`Chinese (Simplified)_China`）与 timezone（如 `Asia/Shanghai`、`PRC`、`China Standard Time`）判断是否中国大陆，是则写入 `huggingface=https://hf-mirror.com`、`pypi=https://mirrors.aliyun.com/pypi/simple`。
- `write_raw_mirror_config()` 先写 `.tmp` 再 `os.replace`，原子落盘；只回填缺失字段，显式的 `null` 不会被覆盖。
- `read_saved_pypi_mirror()` 直接读原始 JSON，可在完整配置加载前、核心依赖修复前调用；`installer_env_with_pypi_mirror()` 把值注入 `INDEX_URL` 传给安装器。

---

## 6. 配置参数

| 参数 | 位置 / 默认 | 作用 |
| --- | --- | --- |
| `package_manager.auto_install_missing_packages` | `utils/config.py:395`，默认 `True` | 缺包时是否免弹窗直接安装；弹窗勾选「不再询问」会置 True 并保存 |
| `package_manager.installer_backend` | `utils/config.py:396`，默认 `'auto'` | `auto/pip/uv/conda-pip`；由工厂注入 `PyPackageManager` |
| `package_manager.extra_install_args` | `utils/config.py:397`，默认 `''` | 追加到每条安装命令的额外 pip 参数（`shlex.split`） |
| `mirrors.pypi` | `utils/config.py:402`，默认 `None` | 注入 `INDEX_URL`；首次启动自动填充 |
| `mirrors.huggingface` | `utils/config.py:401`，默认 `None` | 改写 HuggingFace 下载 URL |
| `INDEX_URL` | 环境变量（由镜像配置生成） | 安装命令的 `-i` |
| `FIND_LINKS` | 环境变量（torch 画像设置） | 安装命令的 `-f` |
| `PIP_PROGRESS_BAR` | 环境变量 | 设置后安装器不再注入进度参数 |
| `BALLONTRANSLATOR_ALLOW_RUNTIME_PACKAGE_UPGRADE` | 环境变量，默认未设 | 设为 `1/true/yes` 关闭原生库版本约束 |
| `PIP_INSTALLER_LOCATION` | 环境变量（Windows 启动器兜底） | pip 缺失时用于自举 get-pip 脚本 |
| `BALLOONTRANS_APP_ROOT` | 环境变量 | 覆盖 `PROGRAM_PATH` 的候选根 |
| `HF_HOME` / `HF_HUB_ENABLE_HF_TRANSFER` | 环境变量 | 模型缓存位置 / 加速传输 |
| `NUMBA_CACHE_DIR` | 环境变量 | 指向项目内 `.btrans_cache/numba` |

命令行开关（`launch.py`）：`--config`、`--headless`、`--qt-api`、`--system_hf_cache`、`--debug` 等。无头模式下所有安装确认弹窗被跳过，缺包只记日志。

---

## 7. 平台与版本兼容事项

| 维度 | 处理要点 |
| --- | --- |
| Windows 内嵌运行时 | embeddable zip + 改 `.pth` + get-pip + uv；目录名须为 `ballontrans_pylibs_win` 才触发用户 site 隔离与同目录 uv 查找 |
| Python 版本 | 支持 3.8–3.12；探针按 `sys.version_info` 条件加入（`websockets` 仅 >=3.9）；`brotli`/`brotlicffi` 按 `sys.implementation.name` 选择 |
| Windows 7 | 需自装 Python 3.8 + PyQt5；启动器 `application_arguments()` 按 Qt 版本选 `windows:fontengine=gdi`（>=6.8）或 `windows:nodirectwrite` |
| macOS | 平台探针为 `objc/Cocoa/Quartz`；依赖含 pyobjc 系列；torch 设备弹窗仅在 win32/linux 出现（`_supports_torch_install_dialog`），MPS 由元数据分析推断 |
| Qt 绑定 | `QT_API` 决定 qtpy 绑定；GDI/Freetype 平台参数由字体后端配置与 Qt 版本共同决定 |
| DLL 冲突 | Windows 上必须在 Qt 导入前预载 MSVC 运行库；依赖 `Microsoft Visual C++ Redistributable x64` |
| 冻结应用 | `sys.frozen` 为真时跳过核心依赖自检 |
| pip 版本差异 | 老 pip 不支持 `raw` 进度，靠 `--help` 探测降级为 `off` |
| ABI 一致性 | 原生模块（numpy/opencv）升级需重启；约束文件只保护「已加载」版本，跨 Python 小版本需换整套环境 |

---

## 8. 常见风险与限制

1. **目录名/布局是隐式契约**：启动器、用户 site 隔离、uv 查找、`.pth` 里的 `..` 都依赖固定目录名与相对位置；改名或换布局会让逻辑静默失效。
2. **上手自举存在脆弱点**：pip 缺失时的兜底依赖 `PIP_INSTALLER_LOCATION`；embeddable Python 默认无 pip，制备脚本必须确保 get-pip 成功，否则启动链路第一步就断。
3. **原生模块「半加载」状态**：导入探针失败后模块可能残留在 `sys.modules`，因此自修复后必须 `os.execv` 重启，不能原地继续。
4. **torch 切换需重启**：已导入 torch 时卸载常失败；版本/设备切换后有窗口期不可用。
5. **网络与镜像误判**：首次镜像选择基于 locale/时区启发式，代理环境会跳过；误判会导致选错源或无法访问。
6. **torch 多命令拆分的一致性**：torch 族走专用 index、其他包走普通源，两条命令任一失败都会中断安装；`INDEX_URL`/`FIND_LINKS` 的组合需按后端与镜像精细处理。
7. **约束文件的局限**：只保护明确列出的原生包；新增原生依赖需同步维护 `RUNTIME_CONSTRAINED_PACKAGES`，否则仍可能被升级。
8. **模型文件不在 pip 体系内**：`data/models` 下的模型需单独下载并做 SHA256 校验（`prepare_local_files.py`），与 pip 依赖是两条独立链路。
9. **无头/失败降级**：无头模式不弹窗，缺包只记录日志并让调用方失败；批处理需自行处理 `on_failure`。
10. **离线不可用**：所有安装默认联网；无网络环境必须预置 wheel 与镜像（`--find-links`）。

---

## 9. 可迁移的参考步骤

按依赖顺序落地，每一步都可独立验证：

1. **确定分发形态**：Windows 选 embeddable Python，Unix 选 venv；固定一个目录名并写进启动脚本（参照 `launch_win.bat` 的 PATH 前缀）。
2. **制备解释器**：下载对应 Python 的 embeddable zip → 解压到约定目录 → 修改 `pythonXX._pth`（`import site` + `..`）→ `get-pip.py` 装 pip → 放入 `uv.exe`。Unix 用 `uv venv --python 3.12 .venv`。
3. **写启动器**：按目录名找 `python.exe`/`python`，设 PATH，做一次 `python -c ""` 与 `python -m pip --help` 健康检查，失败可读地报错；最后 `-m <your_package>` 启动。
4. **启动期治理**：若用 Windows 内嵌包，按 `disable_bundled_windows_user_site()` 隔离用户 site；在导入 Qt 等会改 DLL 搜索路径的库之前预载系统运行库。
5. **声明核心依赖**：`requirements.txt` 用 marker 区分 Python 版本/平台；`pyproject.toml` 限定 Python 版本窗口。
6. **实现安装内核**：移植 `package_installer.py` 的 `resolve_backend` / `build_install_command` / `install` 三件套；坚持 `shell=False`、`dict.fromkeys` 去重、`-i/-f` 由环境变量注入、进度用 `--help` 探测降级。
7. **实现依赖判定**：移植 `PyPackageManager.missing_requirements()` 与包名→导入名映射；加入「伪命名空间包」识别与原生库约束文件。
8. **设计模块依赖元数据**：用 `LazyRegistry` 的 AST 扫描方案，让模块声明 `dependencies` 且启动时无需 import 即可读取（借用 `SafeEval` 处理字面量）。
9. **重型库按需选源**：若有 torch 类库，移植 `torch_install_helper.py` 的设备探测、画像换源、命令拆分、先卸载策略。
10. **网络适配**：移植 `network_mirrors.py` 的首次镜像回填与 `INDEX_URL` 注入；注意原子写与「显式 null 不覆盖」。
11. **交互编排**：用后台线程执行安装（`QThread` 或等价），进度信号驱动 UI；弹窗展示 `preview_command()` 的命令预览，提供「不再询问」；批量安装用去重 + 重试集合防环。
12. **自检与重启**：启动时跑两阶段自检（元数据 → 导入探针），安装后清理 `sys.modules` 并重启进程；无头模式降级为日志 + 失败回调。
13. **回归验证**：分别在「依赖齐全 / 缺核心包 / 缺可选包 / 无网络 / 无头」五种场景验证安装与重启链路。

---

## 10. 代码位置索引（便于核对）

- 启动与隔离：`ballontranslator/launch.py`（`main`, `disable_bundled_windows_user_site`, `preload_msvc_runtime`, `core_requirements_env`, `application_arguments`, `restart`）
- 核心自检：`ballontranslator/utils/core_requirements.py`（`ensure_core_requirements`, `check_core_imports`, `check_core_requirements_file`, `_install_core_requirements_for_failures`）
- 安装内核：`ballontranslator/utils/package_installer.py`（`resolve_backend`, `build_install_command`, `install`, `_run_with_pty`, `_stream_process_output`, `_package_download_progress_payload`）
- 依赖决策：`ballontranslator/utils/py_package_manager.py`（`PyPackageManager`, `missing_requirements`, `resolve_runtime_requirements`, `install`, `_runtime_constraint_files`）
- torch 选源：`ballontranslator/utils/torch_install_helper.py`（`prepare_torch_install_request`, `select_torch_install_profile_for_device`, `detect_nvidia_gpus`, `detect_intel_xpus`）
- 镜像：`ballontranslator/utils/network_mirrors.py`（`auto_fill_network_mirrors`, `installer_env_with_pypi_mirror`, `write_raw_mirror_config`）
- 静态元数据：`ballontranslator/modules/lazy_registry.py`（`SafeEval`, `_scan_file`, `probe_torch_package`）
- 模块把关：`ballontranslator/modules/prepare_local_files.py`（`ensure_module_files`, `MissingDependency`）
- UI 编排：`ballontranslator/ui/module_manager.py`（`_prepare_modules_then`, `_handle_batch_missing_packages`, `on_batch_package_install_finished`）、`ui/packageinstall_thread.py`、`ui/torch_install_dialog.py`、`ui/package_manager.py`、`ui/configpanel.py`
- 配置：`ballontranslator/utils/config.py`（`PackageManagerConfig`, `NetworkMirrorsConfig`）
- 制备/启动脚本：`scripts/install.ps1`, `scripts/install.sh`, `launch_win.bat`, `launch.sh`
- 相关测试：`tests/test_core_requirements.py`, `tests/test_network_mirrors.py`, `tests/test_torch_install_helper.py`
