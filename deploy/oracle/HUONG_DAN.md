# Chạy Web Studio 24/7 miễn phí trên Oracle Cloud (không cần bật máy cá nhân)

## 1. Tạo VM (một lần, ~10 phút)
1. Đăng ký https://www.oracle.com/cloud/free/ (cần thẻ để xác minh, không bị trừ tiền).
2. Compute → Instances → Create instance:
   - Image: **Ubuntu 22.04**
   - Shape: **VM.Standard.A1.Flex** (ARM) → **4 OCPU, 24 GB RAM** (vẫn nằm trong Always Free)
   - Tải về file khóa SSH (`.key`).
3. Không cần mở cổng: link công khai đi qua Cloudflare Tunnel.

## 2. Tải code lên VM (từ máy Windows này)
```powershell
cd d:\ADS
python deploy\huggingface\prepare_hf_bundle.py
scp -i <duong_dan_key>.key -r deploy ubuntu@<IP_VM>:~/deploy
```

## 3. Cài và chạy (trên VM)
```bash
ssh -i <duong_dan_key>.key ubuntu@<IP_VM>
cd ~/deploy
nano oracle/.env        # (tùy chọn) dán GROQ_API_KEY / GEMINI_API_KEY miễn phí
bash oracle/install_oracle_vm.sh
```
Script in ra **PUBLIC URL** `https://xxxx.trycloudflare.com`. VM chạy 24/7, tự bật lại khi reboot.

## Lưu ý
- VM không có GPU: giọng Edge-TTS vẫn nhanh; OmniVoice sẽ chậm (tự fallback sang Edge-TTS).
- Không có OpenCut trên VM (chỉ chạy được ở máy cá nhân); Stage 4 chọn "Hoàn thành" để sang Stage 5.
- Link quick tunnel đổi khi container restart. Muốn link cố định: dùng Cloudflare Named Tunnel (cần tên miền).
- Dữ liệu job nằm trong Docker volume `webstudio_jobs`, nhớ tải video về, đừng giữ lâu.
