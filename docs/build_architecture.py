#!/usr/bin/env python3
"""アーキテクチャ図(architecture.svg / architecture.png)を生成する。
1600x900、Open Sans + BIZ UDPゴシック。白背景の architecture.png と、背景透過の architecture_transparent.png を出力する。

使い方: python3 build_architecture.py   (rsvg-convert が必要)
"""
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = "'Open Sans', 'BIZ UDPGothic', 'BIZ UDPゴシック', Meiryo, 'Noto Sans CJK JP', sans-serif"

PURPLE, BLUE, ORANGE, NAVY = "#6C5CE7", "#2D9CDB", "#E67E22", "#1B263B"
TEXT, SUB, LINE, ARROW = "#3A4A5E", "#8A94A6", "#E2E8F2", "#4A5568"

out = []


def add(s):
    out.append(s)


def text(x, y, s, size=19, fill=TEXT, weight="normal", anchor="start"):
    add(f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" '
        f'text-anchor="{anchor}">{s}</text>')


def card(x, y, w, h, color, title, lines, title_size=24):
    add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="20" fill="#FFFFFF" '
        f'stroke="{LINE}" stroke-width="2"/>')
    add(f'<rect x="{x}" y="{y + 14}" width="10" height="{h - 28}" rx="5" fill="{color}"/>')
    text(x + 28, y + 38, title, title_size, NAVY, "bold")
    ty = y + 66
    for i, (s, sub) in enumerate(lines):
        text(x + 28, ty + i * 26, s, 17 if sub else 19, SUB if sub else TEXT)


def arrow(x1, y1, x2, y2, dashed=False):
    dash = ' stroke-dasharray="8 6"' if dashed else ""
    add(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{ARROW}" stroke-width="3"'
        f'{dash} marker-end="url(#ah)"/>')


def badge(cx, cy, n, r=17, fs=20):
    add(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{NAVY}"/>')
    text(cx, cy + fs * 0.35, str(n), fs, "#FFFFFF", "bold", "middle")


add(f'<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="900" viewBox="0 0 1600 900" '
    f'font-family="{FONT}">')
add('<rect width="1600" height="900" fill="#FFFFFF"/>')
add('<defs><marker id="ah" markerUnits="userSpaceOnUse" markerWidth="14" markerHeight="14" refX="12" refY="7" orient="auto">'
    f'<path d="M0,0 L14,7 L0,14 z" fill="{ARROW}"/></marker></defs>')

# タイトル
text(80, 100, "Button Lease: ボタンを押した間だけ書き込み権限を貸す", 50, NAVY, "bold")
add(f'<rect x="80" y="122" width="120" height="8" rx="4" fill="{PURPLE}"/>')
text(80, 175, "Kiro Crewは常に読み取り専用。Slackの承認依頼をボタンで承認すると、15〜30分だけ書き込み権限を貸す", 26, "#4A5568")

# 列1: Kiro / Button
card(50, 225, 250, 220, PURPLE, "Kiro Crew",
     [("kiro-agent", True), ("常用は読み取り専用", False), ("", False), ("変更は借りた権限で", False)])
card(50, 545, 250, 130, ORANGE, "LTE-M Button",
     [("1クリック = 承認", False), ("長押し = 緊急停止", False), ("SIMグループ: button-lease", True)], 22)

# Slack DM(Kiro Crew から管理者へ)
add(f'<rect x="50" y="462" width="250" height="68" rx="16" fill="#FFFFFF" stroke="{LINE}" stroke-width="2"/>')
add(f'<rect x="50" y="474" width="10" height="44" rx="5" fill="{NAVY}"/>')
text(78, 492, "Slack DM", 20, NAVY, "bold")
text(78, 518, "管理者宛(Kiro Crew)", 17, SUB)

# 列2: API Gateway / Funk
card(400, 225, 200, 220, BLUE, "API Gateway", [("IAM認証", False), ("SigV4署名", False)])
card(400, 555, 200, 110, ORANGE, "SORACOM Funk",
     [("ボタンの押下を", False), ("Lambdaへ転送", False)], 20)

# 列3: Lambda 3本
card(660, 225, 240, 110, BLUE, "認証情報の発行",
     [("Lambda / credentials", True), ("承認後に1回限り", False)])
card(660, 345, 240, 110, BLUE, "依頼の受付",
     [("Lambda / request", True), ("検証して承認待ちへ", False)])
card(660, 555, 240, 110, BLUE, "ボタン受信",
     [("Lambda / button", True), ("承認または緊急停止", False)])

# 列4: 貸出ロール / DynamoDB
card(1000, 215, 260, 130, BLUE, "貸出ロール",
     [("kiro-lease-*", True), ("deploy: 最大30分", False), ("iam: 最大15分", False)])
card(1000, 470, 260, 200, BLUE, "DynamoDB",
     [("依頼・ロック・凍結", False), ("承認待ちは同時に1件", False), ("TTLで自動削除", False)])

# 列5: Slack/Teams / CloudTrail
card(1340, 340, 210, 110, NAVY, "CloudWatch Logs", [("承認依頼の本文", False), ("照合用", True)], 20)
card(1340, 225, 210, 110, NAVY, "CloudTrail", [("SourceIdentity", True), ("にボタン名が残る", False)], 22)

# 緊急停止(赤系の注意色)
add(f'<rect x="1340" y="480" width="210" height="190" rx="20" fill="#FDECEC" stroke="#B23B3B" stroke-width="2"/>')
add('<rect x="1340" y="494" width="10" height="162" rx="5" fill="#B23B3B"/>')
text(1368, 518, "緊急停止", 22, "#B23B3B", "bold")
for i, line in enumerate(["ボタン長押しで", "貸出を凍結し、", "発行済みの", "セッションを失効", "解除は管理者のみ"]):
    text(1368, 548 + i * 26, line, 18, "#3A4A5E")
badge(1520, 515, 8, 15, 18)

# 矢印
arrow(300, 395, 400, 395)      # 1 依頼
arrow(300, 280, 400, 280)      # 5 取得
arrow(600, 395, 660, 395)      # API -> request
arrow(600, 280, 660, 280)      # API -> credentials
arrow(660, 432, 600, 432, dashed=True)  # request -> API: 承認依頼の本文を返す
arrow(400, 432, 300, 432, dashed=True)  # API -> Kiro
text(350, 452, "本文", 15, SUB, "normal", "middle")
arrow(175, 445, 175, 462)      # Kiro -> Slack DM
arrow(175, 530, 175, 545, dashed=True)  # 管理者が確認してボタンへ
arrow(900, 395, 1340, 395, dashed=True)  # 本文をログへ
arrow(900, 430, 1000, 520)     # request -> DynamoDB
arrow(900, 280, 1000, 280)     # 6 AssumeRole
arrow(1260, 280, 1340, 280, dashed=True)  # 監査
arrow(300, 610, 400, 610)      # 3 押下
arrow(600, 610, 660, 610)      # Funk -> button
arrow(900, 610, 1000, 610)     # 4 承認を記録
for cx, cy, n in [(350, 395, 1), (350, 280, 5), (272, 496, 2), (350, 610, 3),
                  (950, 610, 4), (950, 280, 6)]:
    badge(cx, cy, n)
badge(272, 363, 7, 15, 18)  # Kiro カード内: 借りた権限で変更

# 凡例(手順)
add(f'<rect x="50" y="700" width="1500" height="150" rx="20" fill="#FFFFFF" '
    f'stroke="{LINE}" stroke-width="2"/>')
steps = [
    (1, "依頼: ロール・理由・変更内容を送る"),
    (2, "通知: 返された本文をKiro CrewがSlack DMへ"),
    (3, "押下: 内容を確認してボタン → Funk → Lambda"),
    (4, "承認: 1クリックで承認を記録(利用ボタン以外は無視)"),
    (5, "取得: 承認済みなら認証情報を1回だけ受け取る"),
    (6, "発行: 取得の瞬間にAssumeRole(ボタン名つき)"),
    (7, "変更: 借りた権限で変更し、結果をSlack DMへ"),
    (8, "停止: ボタン長押しで凍結と全セッション失効"),
]
for i, (n, s) in enumerate(steps):
    col, row = (0, i) if i < 4 else (1, i - 4)  # 左4件、右4件
    x = 85 + col * 760
    y = 740 + row * 33
    badge(x, y - 6, n, 13, 16)
    text(x + 28, y, s, 19, TEXT)
# フッター: 色の凡例
fx = 80
for color, label in [(PURPLE, "Kiro Crew"), (BLUE, "AWS"), (ORANGE, "SORACOM"), (NAVY, "通知・監査")]:
    add(f'<rect x="{fx}" y="866" width="16" height="16" rx="4" fill="{color}"/>')
    text(fx + 26, 880, label, 18, SUB)
    fx += 26 + len(label) * 15 + 40
add('</svg>')

svg = "\n".join(out)
svg_path = os.path.join(HERE, "architecture.svg")
with open(svg_path, "w", encoding="utf-8") as f:
    f.write(svg)

# 白背景のPNG(既定)と、背景透過のPNG(スライド差し込み用)
png_path = os.path.join(HERE, "architecture.png")
subprocess.run(["rsvg-convert", "-w", "1600", "-h", "900", "-b", "white", svg_path,
                "-o", png_path], check=True)
transparent_svg = os.path.join(HERE, "architecture_transparent.svg")
with open(transparent_svg, "w", encoding="utf-8") as f:
    f.write(svg.replace('<rect width="1600" height="900" fill="#FFFFFF"/>\n', "", 1))
transparent_png = os.path.join(HERE, "architecture_transparent.png")
subprocess.run(["rsvg-convert", "-w", "1600", "-h", "900", "-b", "none", transparent_svg,
                "-o", transparent_png], check=True)
os.remove(transparent_svg)
print(svg_path)
print(png_path)
print(transparent_png)
