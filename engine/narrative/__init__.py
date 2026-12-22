# -*- coding: utf-8 -*-
"""L1 叙事引擎层（engine/narrative/）
=====================================================================
定位：

    叙事引擎层 = 旁白 + 事实清单

· 旁白半边 = 叙述框架槽位——人设位（COC 版 prompts/kp_general.txt）。
  框架在层、内容归实例（换线换装）。
· 事实清单半边 = fact_sheet 红线层机制（本包 fact_sheet.py：
  头行两行制·缺失跳行·尾插不可裁·只登记不猜测）+ fact_sheet_builder 扩展点
  （engine/engine_assembly.py 构造注入；缺省版由 COC 装配工厂装入，其他实例
  传自有版）。
  三数据源（①机制读法为主）：模块 state / 实体表 / AI 工具写入（详见 fact_sheet.py 设计原则段；
  ②架构读法=三消费线通用系架构推论，作注）。

归属判据：换场景（其他实例）——它还在吗？
在 → 本层；不在 → 实例层（L2）。

接线形态：
  (i)   COC 主线 = L0 + L1 + COC 实例件（coc/assembly.build_coc_engine）
  (ii)  其他实例线 = L0 + L1 + 自有件（经 assembly 注入·该实例唯一构造形态）

层内件清单：
  fact_sheet.py —— 事实清单红线层机制实现。

本包 docstring 为 L1 层的定位档案：层定义变更须同步术语表。
"""
