from flask import Flask, render_template, request, redirect, url_for, flash
import sqlite3
import os
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
THU_MUC_GIAO_DIEN = os.path.join(BASE_DIR, "giaodien")
app = Flask(__name__, template_folder=THU_MUC_GIAO_DIEN)

TEN_CO_SO_DU_LIEU = os.path.join(BASE_DIR, "du_lieu_khach_moi.db")

def ket_noi_csdl():
    ket_noi = sqlite3.connect(TEN_CO_SO_DU_LIEU)
    ket_noi.row_factory = sqlite3.Row
    return ket_noi

def khoi_tao_csdl():
    with ket_noi_csdl() as kn:
        kn.execute("""
            CREATE TABLE IF NOT EXISTS danh_sach_phan_hoi (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ho_va_ten TEXT NOT NULL,
                tham_gia TEXT NOT NULL,
                loi_nhan TEXT,
                thoi_gian_gui TEXT NOT NULL
            )
        """)
        kn.commit()

khoi_tao_csdl()

@app.route("/", methods=["GET", "POST"])
def trang_thu_moi():
    if request.method == "POST":
        ho_va_ten = request.form.get("ho_va_ten", "").strip()
        tham_gia = request.form.get("tham_gia")
        loi_nhan = request.form.get("loi_nhan", "").strip()
        thoi_gian_gui = datetime.now().strftime("%d/%m/%Y lúc %H:%M")

        if not ho_va_ten or not tham_gia:
            flash("Vui lòng nhập tên và chọn có tham gia hay không!", "loi")
            return redirect(url_for("trang_thu_moi"))

        with ket_noi_csdl() as kn:
            kn.execute(
                "INSERT INTO danh_sach_phan_hoi (ho_va_ten, tham_gia, loi_nhan, thoi_gian_gui) VALUES (?, ?, ?, ?)",
                (ho_va_ten, tham_gia, loi_nhan, thoi_gian_gui)
            )
            kn.commit()

        return render_template(
            "thu_moi.html", 
            thanh_cong=True, 
            ho_va_ten=ho_va_ten, 
            tham_gia=tham_gia
        )

    return render_template("thu_moi.html", thanh_cong=False)

@app.route("/quan-ly-khach-moi")
def trang_danh_sach():
    with ket_noi_csdl() as kn:
        danh_sach = kn.execute("SELECT * FROM danh_sach_phan_hoi ORDER BY id DESC").fetchall()
        tong_so_co_mat = kn.execute("SELECT COUNT(*) FROM danh_sach_phan_hoi WHERE tham_gia = 'co'").fetchone()[0]
        tong_so_vang_mat = kn.execute("SELECT COUNT(*) FROM danh_sach_phan_hoi WHERE tham_gia = 'khong'").fetchone()[0]

    return render_template(
        "danh_sach.html", 
        danh_sach=danh_sach, 
        tong_so_co_mat=tong_so_co_mat, 
        tong_so_vang_mat=tong_so_vang_mat
    )

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)