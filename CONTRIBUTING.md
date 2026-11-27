# 维护 study-kit

本仓库维护通用版技能，技能目录为 `study-kit/`。本地学习库、已填档案、本机适配与部署备份应存放在仓库外。

## 修改位置

- 用户能力与启动逻辑：`study-kit/SKILL.md`。
- 详细流程：`study-kit/references/`。新增细则时补充入口和 `scripts/build_book.py` 的合并来源清单。
- 交付格式：`study-kit/assets/`。只提交空白模板，不填入真实学习者信息。
- 首次使用说明：`study-kit/用户简明说明.md`；详细场景：`study-kit/IMPORT.md`；GitHub首页：根目录 `README.md`。
- 可选工具：`study-kit/scripts/`；已有回归测试：`study-kit/tests/`。

技能源为准，不直接维护两套不同的规则。`docs/技能书.md` 和 `study-kit/study-kit.flat.md` 必须由构建脚本生成；`docs/book_manifest.json` 记录来源及输出哈希。

## 保留行为

维护时保留首次保存方式告知、每轮1–2问、仅会话模式不落盘、已有档案沿用、纯笔记不自动出题、源文件只读与按真实工具结果记录状态。引用、数据、署名和AI辅助边界统一依 `references/academic_integrity.md`。

不要把联网、OCR、语音识别、视频处理或文档导出写成技能内置能力。跨对话恢复必须有真实共享文件或用户携带摘要，不能承诺读取所有聊天。

## 检查与生成

在仓库根目录运行：

```bash
python -X utf8 -B -m unittest discover -s study-kit/tests -v
python -X utf8 -B study-kit/scripts/build_book.py --output-directory docs --flat-output study-kit/study-kit.flat.md --date 2026-11-18 --overwrite
python -X utf8 -B tools/validate_package.py --update-manifest
python -X utf8 -B tools/validate_package.py
```

以上日期用于本版复现；发布新版本时修改 `metadata.version`、指南与版本日期，并使用新日期构建。`--update-manifest` 在源/合并文档检查通过后才更新清单，严禁用它掩盖缺文件或来源不一致。

测试只在临时目录创建构造资料，不应指向真实学习库。合并前说明实际改动、验证结果和能力限制，不把单次工具测试写成对所有模型或宿主的保证。

报告问题或提交修改时，请使用脱敏的最小复现资料，不上传凭据、已填学习者档案、受限制论文全文或个人学习记录。
