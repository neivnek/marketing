import os
import pandas as pd
from datetime import datetime
from typing import List, Dict, Any

def update_excel_summary(downloaded_items: List[Dict[str, Any]], output_dir: str, excel_filename: str = "Summary_Report.xlsx") -> str:
    """
    Append or create an Excel summary spreadsheet of downloaded videos.
    """
    os.makedirs(output_dir, exist_ok=True)
    excel_path = os.path.join(output_dir, excel_filename)

    rows = []
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for item in downloaded_items:
        tags = item.get("tags", [])
        tags_str = ", ".join(tags) if isinstance(tags, list) else str(tags)

        rows.append({
            "Video ID": item.get("id", ""),
            "Title": item.get("title", ""),
            "Channel": item.get("channel", ""),
            "Views": item.get("views", 0),
            "Duration (s)": item.get("duration", 0),
            "Upload Date": item.get("upload_date", ""),
            "Detected Language": item.get("detected_language", ""),
            "Is Vietnamese": item.get("is_vietnamese", False),
            "Pipeline Triggered": item.get("pipeline_triggered", False),
            "Action": item.get("action", ""),
            "Local File Path": item.get("file_path", ""),
            "Final Video Path": item.get("final_video_path", item.get("file_path", "")),
            "YouTube URL": item.get("url", ""),
            "Tags": tags_str,
            "Downloaded At": now_str,
        })

    new_df = pd.DataFrame(rows)

    if os.path.exists(excel_path):
        try:
            existing_df = pd.read_excel(excel_path)
            combined_df = pd.concat([existing_df, new_df], ignore_index=True)
            # Deduplicate by Video ID, keeping latest
            combined_df = combined_df.drop_duplicates(subset=["Video ID"], keep="last")
        except Exception:
            combined_df = new_df
    else:
        combined_df = new_df

    # Write to Excel with formatting
    with pd.ExcelWriter(excel_path, engine="xlsxwriter") as writer:
        combined_df.to_excel(writer, index=False, sheet_name="Downloaded Videos")
        workbook = writer.book
        worksheet = writer.sheets["Downloaded Videos"]

        header_format = workbook.add_format({
            "bold": True,
            "text_wrap": True,
            "valign": "top",
            "fg_color": "#D7E4BC",
            "border": 1
        })
        for col_num, value in enumerate(combined_df.columns.values):
            worksheet.write(0, col_num, value, header_format)
            # Auto fit column width
            max_len = max(combined_df[value].astype(str).map(len).max(), len(value)) + 3
            worksheet.set_column(col_num, col_num, min(max_len, 50))

    return excel_path
