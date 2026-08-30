"""
====================================================================
  Hybrid Zero-Cost Video Pipeline
  File: core/ads_playbook.py — TikTok/Shop Video Ads Playbook
====================================================================

Playbook chuan hoa kich ban video quang cao TikTok/Shop dua tren
phan tich thuc te video hieu suat cao.

2 cong thuc:
  A. Mot nhan vat xuyen suot  — hanh trinh ca nhan, insight cam xuc
  B. Da nhan vat / Rapid-cut  — bang chung so dong, FOMO, social proof

Duoc inject vao prompt cua Pro Editor va Ultimate Ad de AI tao
kich ban bam sat cong thuc da duoc kiem chung.
"""

# ──────────────────────────────────────────────────────────────────
# Cong thuc A — Mot nhan vat xuyen suot
# ──────────────────────────────────────────────────────────────────

PLAYBOOK_FORMULA_A = """
## FORMULA A — SINGLE CHARACTER JOURNEY:

WHEN TO USE: Serum, skincare cao cap, san pham can "hanh trinh 7-10 ngay", insight cam xuc ro.

STRUCTURE:
1. HOOK (0-4s): Cau hoi hoac tinh huong gay dong cam ca nhan — ngoi thu nhat.
   - Hook ngam hua hen: "day la cau chuyen cua 1 nguoi — theo doi hanh trinh cua ho".
   - visual: can mat nhan vat, bieu cam tu nhien, anh sang doi thuong.

2. PROBLEM (3-10s): Nhan vat CHINH gap van de ro rang (mat nhan, da xin, toc rung...).
   - Cung 1 nhan vat nay xuyen suot — KHONG doi sang nguoi khac.
   - Ke chi tiet qua nhieu khoanh khac khac nhau, cam xuc tang dan.

3. TURNING POINT (10-15s): Phat hien san pham — diem ngat cam xuc ro ret.

4. SOLUTION + BEFORE/AFTER (15-40s):
   - CUNG nhan vat do — same goc may, same anh sang → nguoi xem so sanh duoc.
   - KHONG chen canh nguoi khac dung san pham o day.

5. PROOF (40-50s): Phan ung nguoi xung quanh, con so (ngay dung), cam nhan that.

6. CTA (5-8s cuoi): Loi keu goi tu nhien nhu ban be mach nhau. Gia xuat hien.

CRITICAL RULES for Formula A:
- NEVER swap the main character mid-video — breaks trust instantly.
- NO random couples/unrelated people scenes between problem and solution.
- NO visible filming equipment (lights, boom mic, tripod) in any frame.
- Before/after MUST use same person, same angle, same lighting.
- CTA scene: remove studio setup — use simple self-shot style frame.
- Voiceover must sound like 1 continuous speaker — no robotic equal-length pauses.
"""

# ──────────────────────────────────────────────────────────────────
# Cong thuc B — Da nhan vat / Rapid-cut Social Proof
# ──────────────────────────────────────────────────────────────────

PLAYBOOK_FORMULA_B = """
## FORMULA B — RAPID-CUT SOCIAL PROOF:

WHEN TO USE: San pham gia re, mua nhanh, can FOMO/so dong (kem tri nam, tan nhang, mass-market).

STRUCTURE:
1. HOOK (0-4s): Tieu pham cam xuc ngan KHONG lien quan truc tiep san pham
   (VD: cha gia - con gai, khoang khac bat ngo).
   - Nhan vat nay CHI xuat hien o day de "giat cam xuc" — khong quay lai nua. Dieu do hoan toan on.
   - KHONG dung cau hook ngoi thu nhat ("toi co...") — vi se ngam hua 1 cau chuyen ca nhan.
   - Dung hook pho quat: "Day la ly do hang nghin nguoi dang doi sang..." hoac hook hinh anh thuan.

2. PRICE/CTA BANNER — co dinh tu dau den cuoi:
   - Dai mau noi bat ghi khuyen mai + gia.
   - Xuat hien tu giay dau, nam co dinh gan day khung hinh XUYEN SUOT video.
   - Nguoi xem dung lai o BAT KY giay nao cung thay gia — khong phai doi den canh chot.

3. SOCIAL PROOF CHAIN — chuoi nhieu guong mat, moi canh 1-3s:
   - Luan phien: mat nguoi dung → can da/mat/vung co van de → san pham can → mat nguoi khac → thao tac → lap.
   - Lien tuc doi nguoi la CHU DICH — tao cam giac "so dong dang dung".
   - Moi canh PHAI khac loai hinh anh (mat / macro da / san pham / hanh dong / UGC).

4. MACRO ZOOM — phong dai van de da (nep nhan, dom nau, tan nhang):
   - Khoanh vung tron, phong to "kieu y te".
   - Lap lai 2-3 lan trong video — dramatize pain point bang hinh anh.

5. UGC INSERT (nua cuoi, truoc CTA):
   - 1 doan trong nhu tu quay: rung nhe tu nhien, co the co watermark kieu TikTok.
   - Doi lap voi doan mo dau cinematic → tao cam giac "nguoi that, review that".
   - Tang tin cay ngay truoc khi chot don — quan trong nhat.

6. CTA (5s cuoi): Ngan gon, cap bach. Gia + uu dai.

CRITICAL RULES for Formula B:
- Nhip cat <= 3s/canh — nao nguoi xem chua kip "bam" vao 1 guong mat.
- CTA/gia xuat hien SOM, khong chi o 5s cuoi.
- Luan phien loai hinh anh: mat / macro da / san pham / UGC — khong lap cung 1 kieu shot lien tiep.
- KHONG cat cham (> 3s/canh) — mat toc do, mat FOMO.
- KHONG bo banner CTA/gia → mat nhip ban hang.
"""

# ──────────────────────────────────────────────────────────────────
# Checklist kiem tra truoc khi xuat ban
# ──────────────────────────────────────────────────────────────────

PLAYBOOK_CHECKLIST = """
## PRE-PUBLISH CHECKLIST:
- Da chon ro 1 trong 2 cong thuc (A hoac B) — khong tron nua voi.
- [A] Before/after cung 1 nguoi, cung goc may, cung anh sang.
- [B] Nhip cat <= 3s/canh, co luan phien loai hinh anh (mat / macro da / san pham / UGC).
- CTA/gia xuat hien SOM va ton tai xuyen suot (khong chi o 5s cuoi).
- Khong co thiet bi quay (den, boom mic, chan may) lot vao khung.
- VO/caption lien mach — khong co khoang lang deu dan giua cac cau.
- Ban 1 san pham cu the — canh chot khong dan nhieu SP khac gay nhieu.
- Co it nhat 1 doan tao cam giac "that" (UGC/tu quay/rung nhe) truoc CTA.
"""

# ──────────────────────────────────────────────────────────────────
# Prompt injection helpers
# ──────────────────────────────────────────────────────────────────

def get_playbook_injection(formula: str = "auto", product_type: str = "") -> str:
    """
    Tra ve doan prompt inject vao AI creative director.

    Parameters
    ----------
    formula : "A" | "B" | "auto"
        "auto" -> AI tu chon cong thuc phu hop dua tren product_type.
    product_type : str
        Mo ta ngan loai san pham de AI chon cong thuc khi formula="auto".
    """
    formula = formula.upper().strip()

    if formula == "A":
        chosen = PLAYBOOK_FORMULA_A
        header = "AD PLAYBOOK — FORMULA A (Single Character Journey):\n"
    elif formula == "B":
        chosen = PLAYBOOK_FORMULA_B
        header = "AD PLAYBOOK — FORMULA B (Rapid-cut Social Proof):\n"
    else:
        # Auto: inject ca 2 va de AI chon
        header = (
            "AD PLAYBOOK — Chon 1 trong 2 cong thuc phu hop voi san pham nay:\n"
            f"Product type hint: {product_type}\n\n"
            "RULE: Pick ONE formula only. NEVER mix A and B halfway.\n"
            "- Formula A: neu san pham can hanh trinh ca nhan / insight cam xuc sau (serum, hair care cao cap...)\n"
            "- Formula B: neu san pham gia re / mua nhanh / can FOMO so dong (kem nam, tan nhang, mass-market...)\n\n"
        )
        chosen = PLAYBOOK_FORMULA_A + "\n\n" + PLAYBOOK_FORMULA_B

    return header + chosen + "\n\n" + PLAYBOOK_CHECKLIST
