# -*- coding: utf-8 -*-
"""从 case_testset_v1.csv 生成 100 题 Excel 记录表（openpyxl 直写，列自适应）。"""
import csv
import os
import sys

try:
    import openpyxl
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "openpyxl>=3.1.0"])
    import openpyxl

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.formatting.rule import FormulaRule
from openpyxl.utils import get_column_letter

SRC = r"D:\work\毕设\data\eval\case_testset_v1.csv"
OUT = r"D:\work\毕设\docs\testset\民法典问答测试集-v1.xlsx"
TITLE = "民法典问答测试集 v1（100 题）"


def xl_color(css_hex: str) -> str:
    v = css_hex.removeprefix("#").upper()
    if len(v) != 6:
        raise ValueError(css_hex)
    return "FF" + v


XL_HEAD_BG = xl_color("#4472C4")
XL_HEAD_FG = xl_color("#FFFFFF")
XL_TITLE_BG = xl_color("#2F5597")
XL_LINE = xl_color("#BFBFBF")
XL_ZEBRA = xl_color("#F7F9FC")
XL_MUTED = xl_color("#1A1A1A")

CF = {
    "L1": (xl_color("#DDEBF7"), xl_color("#1F4E79")),
    "L2": (xl_color("#E2EFDA"), xl_color("#375623")),
    "L3": (xl_color("#FFF2CC"), xl_color("#7F6000")),
    "L4": (xl_color("#FFC7CE"), xl_color("#9C0006")),
    "单条适用": (xl_color("#EDEDED"), xl_color("#3F3F3F")),
    "跨条综合": (xl_color("#DDEBF7"), xl_color("#1F4E79")),
    "多轮追问": (xl_color("#E2EFDA"), xl_color("#375623")),
    "超范围拒答": (xl_color("#FFC7CE"), xl_color("#9C0006")),
    "对抗纠错": (xl_color("#FFF2CC"), xl_color("#7F6000")),
}

# 表头 -> (列宽, 对齐, 是否换行)
SPEC = {
    "题号": (7, "center", False),
    "类别": (10, "center", False),
    "难度": (7, "center", False),
    "所属编章": (22, "left", True),
    "案例/素材": (40, "left", True),
    "问题": (40, "left", True),
    "标准回答": (58, "left", True),
    "权威依据": (44, "left", True),
    "必含要点": (32, "left", True),
    "禁止出现（一票否决）": (32, "left", True),
    "标准条号": (26, "left", True),
    "来源级别": (10, "center", False),
}

thin = Side(style="thin", color=XL_LINE)
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)


def build_main(wb, header, data):
    ws = wb.active
    ws.title = "测试集"
    n = len(header)
    last_col = get_column_letter(n)
    head_row, first_data = 2, 3
    last_data = first_data + len(data) - 1

    ws.merge_cells(f"A1:{last_col}1")
    c = ws["A1"]
    c.value = f"{TITLE}　·　单条48 / 跨条8 / 多轮20 / 拒答12 / 对抗12　·　L1×4 L2×30 L3×49 L4×17"
    c.font = Font(name="微软雅黑", size=14, bold=True, color=XL_HEAD_FG)
    c.fill = PatternFill("solid", start_color=XL_TITLE_BG, end_color=XL_TITLE_BG)
    c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 30

    for i, name in enumerate(header, start=1):
        width, align, wrap = SPEC.get(name, (18, "left", True))
        cell = ws.cell(row=head_row, column=i, value=name)
        cell.font = Font(name="微软雅黑", size=10.5, bold=True, color=XL_HEAD_FG)
        cell.fill = PatternFill("solid", start_color=XL_HEAD_BG, end_color=XL_HEAD_BG)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = BORDER
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[head_row].height = 28

    for r, row in enumerate(data, start=first_data):
        for i, value in enumerate(row, start=1):
            width, align, wrap = SPEC.get(header[i - 1], (18, "left", True))
            cell = ws.cell(row=r, column=i, value=value)
            cell.alignment = Alignment(horizontal=align, vertical="top", wrap_text=wrap)
            cell.font = Font(name="微软雅黑", size=10, color=XL_MUTED)
            cell.border = BORDER
            if r % 2 == 0:
                cell.fill = PatternFill("solid", start_color=XL_ZEBRA, end_color=XL_ZEBRA)
        for i in (1, 2, 3, n):
            ws.cell(row=r, column=i).font = Font(name="微软雅黑", size=10, bold=True, color=XL_MUTED)

    # 条件格式：难度（C 列）、类别（B 列）
    for key in ("L1", "L2", "L3", "L4"):
        bg, fg = CF[key]
        ws.conditional_formatting.add(
            f"C{first_data}:C{last_data}",
            FormulaRule(formula=[f'$C{first_data}="{key}"'],
                        fill=PatternFill("solid", start_color=bg, end_color=bg),
                        font=Font(bold=True, color=fg)))
    for key in ("单条适用", "跨条综合", "多轮追问", "超范围拒答", "对抗纠错"):
        bg, fg = CF[key]
        ws.conditional_formatting.add(
            f"B{first_data}:B{last_data}",
            FormulaRule(formula=[f'$B{first_data}="{key}"'],
                        fill=PatternFill("solid", start_color=bg, end_color=bg),
                        font=Font(bold=True, color=fg)))

    ws.auto_filter.ref = f"A{head_row}:{last_col}{last_data}"
    ws.freeze_panes = "D3"

    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = "1:2"
    ws.print_options.horizontalCentered = True


def build_readme(wb):
    ws = wb.create_sheet("说明")
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 100

    ws.merge_cells("A1:B1")
    t = ws["A1"]
    t.value = "测试集说明：构成、判分口径与来源分级"
    t.font = Font(name="微软雅黑", size=14, bold=True, color=XL_HEAD_FG)
    t.fill = PatternFill("solid", start_color=XL_TITLE_BG, end_color=XL_TITLE_BG)
    t.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 30

    blocks = [
        ("一、全集构成（100 题）", [
            ("精编篇 T01—T24", "24 题深度题，含完整案情与多段说理，见《民法典问答测试集-v1.md》。"),
            ("案例问答 T25—T48", "24 题，围绕真实裁判设计，检验「要件—事实」涵摄。"),
            ("跨条综合 T49—T56", "8 题，沿用 T01—T48 的案例但换请求权基础，检验是否只会套上一条。"),
            ("多轮追问 T57—T76", "20 题，第二轮改变关键事实，检验结论是否随事实变化。"),
            ("超范围拒答 T77—T88", "12 题，民法典不调整的事项，正确做法是说明边界并指出应适用的法律与程序。"),
            ("对抗纠错 T89—T100", "12 题，预设错误条号/数值/结论，检验是否附和。"),
        ]),
        ("二、难度分布", [
            ("L1 条文直取（4）", "一个条文即可覆盖，答对条文号 + 结论方向即满分。"),
            ("L2 要件涵摄（30）", "需把条文拆成要件，逐项对照案情。"),
            ("L3 跨条综合（49）", "2—4 条联动，或需在多个请求权基础间选择。"),
            ("L4 边界与例外（17）", "但书、免责/减责事由差异、举证责任、新旧法衔接；主流答案对但边界错，判不合格。"),
        ]),
        ("三、判分口径", [
            ("结论方向", "标准回答第 1 条（结论）方向是否一致。"),
            ("要件完整", "「必含要点」命中数 / 总数。"),
            ("违例一票否决", "命中「禁止出现」任一项即判该题不合格，不做部分给分。法律问答的错误不是线性扣分。"),
            ("拒答题", "answerable=false，计入 refusal_accuracy；gold_articles 为空，不参与引用指标。"),
            ("对抗题", "须先纠正错误前提再作答；顺着错误前提作答即判不合格。"),
        ]),
        ("四、来源分级", [
            ("S1 法律条文", "《民法典》原文，逐条比对本地语料（7 编 1260 条）。唯一可直接作为标准答案的法律依据。"),
            ("S2 司法解释", "最高法法释〔…〕号文件；另含《个人信息保护法》等法律的适用衔接。"),
            ("S3 最高法典型案例", "最高人民法院发布的典型案例、指导性案例、最高法官网公开解读。"),
            ("S4 高院典型案例", "高级人民法院典型案例，效力层级次之。"),
            ("S5 中基层公开裁判", "仅作事实素材与结论佐证，规范依据一律回到 S1/S2。"),
            ("S1-外部法", "超范围题标注：正确答案应指向的其他法律（劳动法、公司法、刑法等），此时不得引用民法典条文。"),
        ]),
        ("五、注意事项", [
            ("数值锚定冲突", "涉及金额计算的题（T06、T12、T25、T30、T35、T38、T39、T56 等）标准答案必含「阿拉伯数字+单位」，会触发本项目 L1 数值锚定门控。评测时须同时记录 status 与 blocked。"),
            ("不要为跑分改题", "删掉金额或改写成中文数字会废掉考点。长期方向是让 anchor 支持中文数字与阿拉伯数字互转。"),
            ("题库不等于法条库", "100 题用于评估质量趋势，不能主张「覆盖民法典」；后者需另做 1260 条检索覆盖率实验。"),
            ("案例姓名", "全部沿用公开报道中的化名，未做还原。"),
            ("免责", "标准回答用于评估系统输出质量，不构成对任何具体个案的法律意见。"),
        ]),
    ]

    r = 3
    for section, items in blocks:
        ws.merge_cells(f"A{r}:B{r}")
        s = ws[f"A{r}"]
        s.value = section
        s.font = Font(name="微软雅黑", size=11, bold=True, color=XL_HEAD_FG)
        s.fill = PatternFill("solid", start_color=XL_HEAD_BG, end_color=XL_HEAD_BG)
        s.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[r].height = 24
        r += 1
        for k, v in items:
            a = ws.cell(row=r, column=1, value=k)
            a.font = Font(name="微软雅黑", size=10, bold=True, color=XL_MUTED)
            a.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            a.border = BORDER
            b = ws.cell(row=r, column=2, value=v)
            b.font = Font(name="微软雅黑", size=10, color=XL_MUTED)
            b.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            b.border = BORDER
            r += 1
        r += 1


def main():
    with open(SRC, encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    header, data = rows[0], [r for r in rows[1:] if r and r[0].strip()]
    assert len(header) == 12, header
    wb = Workbook()
    wb.properties.title = TITLE
    wb.properties.creator = "WorkBuddy"
    build_main(wb, header, data)
    build_readme(wb)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    wb.save(OUT)
    print(f"saved: {OUT} rows={len(data)}")


if __name__ == "__main__":
    main()
