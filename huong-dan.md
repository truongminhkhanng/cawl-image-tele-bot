Bạn là một senior Python backend engineer và DevOps engineer. Hãy xây dựng hoàn chỉnh một Telegram bot chạy trên VPS bằng Docker, sử dụng dự án gallery-dl tại:

https://github.com/mikf/gallery-dl.git

Không viết demo hoặc pseudo-code. Hãy tạo toàn bộ source code, cấu hình Docker, test và README để tôi chỉ cần điền BOT_TOKEN rồi chạy bằng `docker compose up -d --build`.

# 1. Mục tiêu

Tạo một Telegram bot cá nhân có khả năng:

1. Khi người dùng gửi URL profile/gallery của Instagram, Facebook, X/Twitter hoặc website được gallery-dl hỗ trợ:

   * Tải toàn bộ media có thể truy cập từ URL.
   * Không đợi tải xong toàn bộ.
   * Mỗi khi tải hoàn chỉnh được một file, lập tức gửi file đó cho người dùng trên Telegram.
   * Vừa tải vừa gửi theo mô hình producer-consumer.

2. Khi người dùng gửi URL của một ảnh trực tiếp:

   * Chỉ tải và gửi ảnh đó.

3. Khi gửi URL của một bài đăng:

   * Tải toàn bộ ảnh/video thuộc bài đăng đó.
   * Không tự chuyển sang tải toàn bộ profile trừ khi URL thật sự là URL profile/gallery.

4. Khoảng nghỉ giữa các lượt tải media:

   * Dùng gallery-dl với `--sleep 2-4`.
   * Khoảng nghỉ phải ngẫu nhiên từ 2 đến 4 giây.
   * Cho phép thay đổi bằng biến môi trường `DOWNLOAD_SLEEP_RANGE`.

5. Mỗi file tải xong phải được gửi ngay:

   * Không đợi toàn bộ job hoàn thành.
   * Sau khi Telegram xác nhận gửi file thành công, xóa file đó ngay khỏi VPS.
   * Cuối job phải xóa toàn bộ thư mục tạm còn sót lại, kể cả job lỗi hoặc bị hủy.

6. Bot phải nhận cookie file do tôi gửi qua Telegram:

   * `ig.txt` hoặc `instagram.txt` dành cho Instagram.
   * `fb.txt` hoặc `facebook.txt` dành cho Facebook.
   * `x.txt` hoặc `twitter.txt` dành cho X/Twitter.
   * Cookie phải ở định dạng Mozilla/Netscape cookies.txt.
   * Cookie được lưu riêng theo Telegram user ID.
   * Không bao giờ in nội dung cookie vào log.
   * Không gửi lại cookie trong tin nhắn.
   * File cookie phải có permission `0600`.

# 2. Công nghệ bắt buộc

Sử dụng:

* Python 3.12.
* aiogram 3.x.
* asyncio.
* `asyncio.create_subprocess_exec`.
* gallery-dl được clone từ GitHub trong quá trình build Docker.
* Docker Compose.
* Long polling, không cần domain hoặc webhook.
* SQLite hoặc file JSON nhỏ chỉ khi thực sự cần lưu metadata; không dùng database nặng.
* `pathlib.Path` cho tất cả xử lý đường dẫn.
* Logging chuẩn của Python, có cơ chế che token, cookie và query string nhạy cảm.

Không sử dụng:

* `shell=True`.
* Ghép URL người dùng vào command string.
* `os.system`.
* Đọc toàn bộ video/file lớn vào RAM.
* Lưu media lâu dài trên VPS.
* Ghi BOT_TOKEN vào source code.

# 3. Cấu trúc dự án

Tạo cấu trúc tương tự:

```text
telegram-gallery-bot/
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── config.py
│   ├── handlers.py
│   ├── downloader.py
│   ├── sender.py
│   ├── cookies.py
│   ├── jobs.py
│   ├── security.py
│   ├── cleanup.py
│   ├── models.py
│   ├── logging_config.py
│   └── healthcheck.py
├── tests/
│   ├── test_security.py
│   ├── test_cookies.py
│   ├── test_cleanup.py
│   └── test_downloader_output.py
├── data/
│   ├── cookies/
│   └── jobs/
├── gallery-dl.conf
├── requirements.txt
├── Dockerfile
├── compose.yaml
├── .env.example
├── .dockerignore
├── .gitignore
└── README.md
```

Có thể điều chỉnh cấu trúc nếu có lý do kỹ thuật hợp lý, nhưng phải giữ code rõ ràng và tách module.

# 4. Quyền truy cập bot

Bot mặc định là bot cá nhân.

Biến môi trường:

```env
BOT_TOKEN=
ALLOWED_USER_IDS=123456789
```

Yêu cầu:

* Chỉ Telegram user ID nằm trong `ALLOWED_USER_IDS` mới được dùng bot.
* Người khác nhận thông báo ngắn rằng bot không công khai.
* Không được cho người lạ upload cookie.
* Hỗ trợ nhiều user ID, phân cách bằng dấu phẩy.
* Cookie và job của từng user phải được cách ly tuyệt đối.

# 5. Lệnh Telegram

Triển khai các lệnh:

```text
/start
/help
/status
/cancel
/cookies
/deletecookie <platform>
/cleanup
```

Ý nghĩa:

* `/start`: giới thiệu ngắn cách gửi URL và cookie.
* `/help`: hướng dẫn chi tiết.
* `/status`: job hiện tại, số file đã tải, đã gửi, lỗi và dung lượng tạm.
* `/cancel`: dừng job đang chạy của user.
* `/cookies`: chỉ hiển thị nền tảng nào đã có cookie, thời gian cập nhật và kích thước file; không hiển thị nội dung.
* `/deletecookie instagram|facebook|twitter`: xóa cookie tương ứng.
* `/cleanup`: xóa các job tạm đã kết thúc hoặc bị bỏ dở của chính user.

Bot text hiển thị bằng tiếng Việt. Tên biến, class, function và comment code dùng tiếng Anh rõ ràng.

# 6. Xử lý cookie file

Khi người dùng gửi document `.txt`:

1. Chỉ nhận file nhỏ hơn hoặc bằng `COOKIE_MAX_SIZE_MB`, mặc định 2 MB.
2. Chỉ nhận tên file thuộc danh sách alias được hỗ trợ.
3. Chuẩn hóa tên:

   * `ig.txt`, `instagram.txt` → `instagram.txt`
   * `fb.txt`, `facebook.txt` → `facebook.txt`
   * `x.txt`, `twitter.txt` → `twitter.txt`
4. Kiểm tra file là text, không chứa null byte.
5. Kiểm tra sơ bộ định dạng Netscape:

   * Cho phép comment bắt đầu bằng `#`.
   * Dòng cookie hợp lệ cần có các trường tab-separated phù hợp.
   * Không cần từ chối chỉ vì thiếu header nếu các dòng cookie vẫn hợp lệ.
6. Lưu tại:

```text
/data/cookies/<telegram_user_id>/<platform>.txt
```

7. Ghi file bằng cách atomic:

   * Ghi vào file tạm.
   * `fsync`.
   * `os.replace`.
   * `chmod 0600`.
8. Không lưu bản upload tạm sau khi hoàn tất.
9. Không log nội dung, hash đầy đủ hoặc token cookie.
10. Tin nhắn phản hồi:

```text
✅ Đã cập nhật cookie Instagram.
Cookie được lưu riêng và không hiển thị trong log.
```

# 7. Nhận và kiểm tra URL

Khi người dùng gửi text:

* Tìm URL HTTP hoặc HTTPS trong tin nhắn.
* Chỉ xử lý một URL mỗi tin nhắn trong phiên bản đầu tiên.
* Từ chối:

  * `file://`
  * `ftp://`
  * URL có username/password trong authority.
  * localhost.
  * loopback IP.
  * private IP.
  * link-local IP.
  * multicast IP.
  * metadata endpoint như `169.254.169.254`.
* Thực hiện kiểm tra SSRF cả trước và sau DNS resolution.
* Không tải arbitrary local path.
* Giới hạn chiều dài URL.
* Không hiển thị toàn bộ query string nhạy cảm trong log.

Không hard-code rằng mọi URL Facebook, Instagram hoặc X đều luôn tải được. Các website có thể thay đổi hoặc yêu cầu cookie. Khi gallery-dl không hỗ trợ URL hoặc cookie hết hạn, trả lỗi dễ hiểu bằng tiếng Việt.

# 8. Phát hiện cookie phù hợp

Dựa vào hostname URL:

* `instagram.com`, `www.instagram.com` → Instagram cookie.
* `facebook.com`, `www.facebook.com`, `m.facebook.com`, `fb.watch` → Facebook cookie.
* `x.com`, `www.x.com`, `twitter.com`, `www.twitter.com` → Twitter cookie.

Nếu có cookie tương ứng, thêm:

```text
--cookies /data/cookies/<user_id>/<platform>.txt
```

Nếu không có cookie:

* Vẫn thử tải nội dung public.
* Nếu gallery-dl báo cần đăng nhập, hướng dẫn người dùng gửi đúng file cookie.
* Không tự dùng cookie của user khác.
* Không dùng username/password login.

# 9. Chạy gallery-dl

Mỗi job có thư mục riêng:

```text
/data/jobs/<telegram_user_id>/<job_id>/
```

Dùng `asyncio.create_subprocess_exec` và truyền từng argument riêng biệt.

Command cơ bản:

```text
gallery-dl
--config-ignore
--no-input
--destination <job_directory>
--sleep 2-4
--retries 4
--http-timeout 30
--restrict-filenames unix
--Print after:__GDL_FILE__{_path}
<optional --cookies cookie_path>
<url>
```

Lưu ý:

* Kiểm tra cú pháp `--Print` tương thích với phiên bản gallery-dl được clone.
* Mục tiêu là gallery-dl vẫn tải file và in ra một dòng có prefix `__GDL_FILE__` sau khi từng file hoàn chỉnh.
* Nếu `{_path}` không phải keyword chính xác ở phiên bản hiện tại, kiểm tra tài liệu hoặc `gallery-dl -K` và dùng keyword trả về absolute/real path tương đương.
* Không dùng `--exec` với command shell để gửi Telegram.
* Không parse các dòng log bình thường như đường dẫn file.
* Chỉ parse dòng có prefix riêng.
* Dùng stdout cho event file và stderr cho log/lỗi.
* Không để deadlock khi stdout hoặc stderr tạo nhiều dữ liệu; đọc đồng thời bằng các coroutine riêng.

Khi nhận dòng:

```text
__GDL_FILE__/data/jobs/123/job-id/example.jpg
```

hãy:

1. Chuẩn hóa đường dẫn bằng `Path.resolve()`.
2. Xác nhận file nằm bên trong đúng job directory.
3. Từ chối path traversal hoặc symlink thoát ra ngoài.
4. Kiểm tra file tồn tại.
5. Bỏ qua file `.part`, `.tmp`, metadata JSON và file không phải media, trừ khi cấu hình cho phép.
6. Kiểm tra kích thước file ổn định trước khi enqueue gửi.
7. Đưa file vào `asyncio.Queue` cho sender coroutine.

# 10. Producer-consumer và vừa tải vừa gửi

Thiết kế mỗi job có:

* Một downloader coroutine chạy gallery-dl.
* Một stdout parser coroutine.
* Một stderr reader coroutine.
* Một sender worker.
* Một bounded `asyncio.Queue`.

Luồng hoạt động:

```text
Telegram URL
    ↓
Create isolated job directory
    ↓
Start gallery-dl subprocess
    ↓
gallery-dl completes file 1
    ↓
stdout emits __GDL_FILE__...
    ↓
enqueue file 1
    ↓
Telegram sender sends file 1
    ↓
delete file 1 after success

Trong lúc đó gallery-dl tiếp tục tải file 2, file 3...
```

Yêu cầu:

* Không đợi subprocess kết thúc mới gửi.
* Queue có giới hạn, mặc định 10.
* Mỗi user chỉ được chạy một job tại một thời điểm.
* Global concurrency mặc định là 1, cấu hình bằng `MAX_CONCURRENT_JOBS`.
* URL gửi thêm trong lúc đang chạy phải được báo rằng user cần chờ hoặc `/cancel`.
* Không tạo hàng trăm process gallery-dl đồng thời.
* Sender và downloader phải được dừng sạch khi `/cancel`.

# 11. Gửi file lên Telegram

Không đọc toàn bộ file vào bytes.

Dùng cơ chế upload file từ filesystem của aiogram, ví dụ `FSInputFile`.

Phân loại:

* JPEG, JPG, PNG, WEBP:

  * Dùng `send_photo` khi phù hợp.
  * Nếu Telegram từ chối do kích thước, định dạng hoặc kích thước ảnh, fallback sang `send_document`.
* MP4:

  * Thử `send_video`.
  * Nếu thất bại do định dạng, fallback sang `send_document`.
* GIF:

  * Thử `send_animation`.
  * Fallback `send_document`.
* Các định dạng còn lại:

  * `send_document`.

Thêm biến môi trường:

```env
SEND_IMAGES_AS_DOCUMENT=false
```

Nếu là `true`, gửi ảnh dưới dạng document để giữ nguyên chất lượng.

Caption ngắn:

```text
📥 12 • example.jpg
```

Không đưa cookie, filesystem path hoặc URL có query token vào caption.

Mỗi file gửi thất bại:

* Retry tối đa 3 lần.
* Backoff hợp lý và xử lý Telegram `RetryAfter`.
* Không xóa file trước khi gửi thành công.
* Sau khi hết retry:

  * Tăng bộ đếm failed.
  * Báo lỗi ngắn.
  * Xóa file để không làm đầy VPS.

# 12. Giới hạn dung lượng Telegram

Hỗ trợ hai chế độ.

## Chế độ cloud mặc định

```env
TELEGRAM_API_BASE_URL=https://api.telegram.org
MAX_TELEGRAM_UPLOAD_MB=49
```

Nếu file lớn hơn giới hạn:

* Không retry upload vô hạn.
* Báo:

```text
⚠️ Không thể gửi file example.mp4 vì vượt giới hạn upload của Telegram Bot API đang cấu hình.
```

* Sau đó xóa file khỏi VPS.
* Tiếp tục xử lý file kế tiếp.

## Chế độ Local Bot API Server

Code bot phải cho phép cấu hình base URL khác:

```env
TELEGRAM_API_BASE_URL=http://telegram-bot-api:8081
MAX_TELEGRAM_UPLOAD_MB=1990
```

Không bắt buộc bật Local Bot API trong cấu hình mặc định, nhưng README phải có một mục hướng dẫn tùy chọn cho file lớn.

Nếu triển khai service Local Bot API trong Compose profile riêng, dùng biến:

```env
TELEGRAM_API_ID=
TELEGRAM_API_HASH=
```

Không hard-code các giá trị này.

# 13. Xóa file và quản lý ổ đĩa

Đây là yêu cầu quan trọng nhất.

Sau mỗi upload thành công:

```python
await send_file(...)
file_path.unlink(missing_ok=True)
```

Dùng `try/finally` để đảm bảo cleanup.

Khi job kết thúc, lỗi hoặc bị cancel:

1. Dừng gallery-dl.
2. Chờ tối đa 5 giây.
3. Nếu chưa dừng thì kill process.
4. Dừng sender sau khi xử lý queue theo chiến lược phù hợp.
5. Xóa mọi file còn lại trong job directory.
6. Xóa job directory.
7. Không xóa cookie.
8. Gửi tổng kết rằng thư mục tạm đã được dọn.

Khi bot startup:

* Quét `/data/jobs`.
* Xóa thư mục job cũ hơn `STALE_JOB_HOURS`, mặc định 6 giờ.
* Không follow symlink.
* Không xóa file ngoài `/data/jobs`.

Thêm giới hạn:

```env
MAX_JOB_FILES=5000
MAX_JOB_TOTAL_GB=10
MIN_FREE_DISK_GB=2
STALE_JOB_HOURS=6
```

Trước khi tạo job:

* Kiểm tra dung lượng trống.
* Nếu thấp hơn `MIN_FREE_DISK_GB`, từ chối job và yêu cầu dọn VPS.
* Trong quá trình tải, giám sát tổng số file và dung lượng job.
* Khi vượt giới hạn, cancel gallery-dl và cleanup.

# 14. Trạng thái và thông báo

Khi nhận URL:

```text
⏳ Đã nhận URL.
Bot đang bắt đầu tải và sẽ gửi từng file ngay khi tải xong.
```

Tin nhắn trạng thái có thể được edit tối đa mỗi 8–10 giây để tránh Telegram flood:

```text
📥 Đang xử lý

Đã tải: 25
Đã gửi: 23
Đang chờ gửi: 2
Lỗi: 0
Dung lượng tạm: 18.4 MB
```

Không edit progress sau mỗi file nếu điều đó tạo quá nhiều request.

Khi hoàn thành:

```text
✅ Hoàn tất

Đã tải: 120
Đã gửi: 118
Lỗi: 2
Thời gian: 18 phút 32 giây
🧹 Dữ liệu tạm đã được xóa khỏi VPS.
```

Khi không tìm thấy media:

```text
⚠️ Không tìm thấy media có thể tải.

Nguyên nhân có thể là:
• URL không được gallery-dl hỗ trợ
• Nội dung riêng tư
• Cookie thiếu hoặc hết hạn
• Website vừa thay đổi cấu trúc
```

# 15. Hủy job

`/cancel` phải:

* Đánh dấu cancellation event.
* Gửi SIGTERM cho process gallery-dl.
* Sau tối đa 5 giây, dùng SIGKILL nếu cần.
* Không để zombie process.
* Hủy hoặc hoàn tất sender worker an toàn.
* Cleanup toàn bộ media tạm.
* Giữ nguyên cookie.
* Phản hồi:

```text
🛑 Đã hủy job và xóa dữ liệu tạm.
```

# 16. Download ảnh trực tiếp

Đầu tiên luôn thử gallery-dl.

Nếu gallery-dl báo unsupported URL và URL có vẻ là direct media:

* Có thể fallback sang aiohttp.
* Chỉ cho phép HTTP/HTTPS public address.
* Áp dụng đầy đủ SSRF validation.
* Giới hạn redirect, tối đa 5.
* Kiểm tra lại SSRF trên mỗi redirect.
* Có timeout.
* Stream response xuống disk theo chunk.
* Không đọc toàn bộ vào RAM.
* Chỉ chấp nhận content type ảnh/video được cấu hình.
* Áp dụng giới hạn dung lượng.
* Sau khi download xong, enqueue vào cùng sender pipeline.
* Không fallback cho HTML page bất kỳ.

# 17. Gallery-dl configuration

Tạo `gallery-dl.conf` tối giản và an toàn.

Yêu cầu:

* Base directory được command override theo từng job.
* Không ghi metadata thừa mặc định.
* Không lưu archive database trong job nếu không cần.
* Không ghi cookie export.
* Không ghi response page debug.
* Dùng filename an toàn.
* Cho phép tùy chỉnh extractor trong tương lai.

Không dùng một download archive toàn cục làm cho user không thể tải lại cùng URL. Mỗi lần người dùng gửi URL phải có thể tải lại từ đầu, trừ khi sau này bật tính năng archive bằng cấu hình riêng.

# 18. Bảo mật

Bắt buộc:

* Chạy container bằng non-root user.
* Cookie directory không public.
* Không mount Docker socket.
* Không dùng privileged mode.
* Không expose port ở chế độ long polling.
* Dùng `no-new-privileges:true`.
* Có thể dùng read-only root filesystem nếu vẫn đảm bảo `/data` và `/tmp` ghi được.
* Không log BOT_TOKEN.
* Không log cookie.
* Không log Telegram file download URL chứa token.
* Không log URL đầy đủ nếu có query parameter nhạy cảm.
* Chống command injection.
* Chống path traversal.
* Chống symlink escape.
* Chống SSRF.
* Giới hạn kích thước cookie.
* Giới hạn kích thước job.
* Giới hạn concurrency.
* Không hỗ trợ truy cập trái phép vào nội dung riêng tư.

Bot chỉ được sử dụng để tải nội dung công khai hoặc nội dung mà chủ bot có quyền truy cập và quyền lưu trữ. Không triển khai bypass DRM, paywall, CAPTCHA, quyền riêng tư hoặc cơ chế bảo vệ truy cập. Cookie chỉ là session của tài khoản do chủ bot sở hữu và tự cung cấp.

# 19. Dockerfile

Dockerfile cần:

* Base image Python 3.12 slim.
* Cài `git`, `ffmpeg`, `ca-certificates` và dependency cần thiết.
* Clone:

```bash
git clone --depth 1 https://github.com/mikf/gallery-dl.git /opt/gallery-dl
```

* Cài gallery-dl từ source vừa clone.
* Cài requirements.
* Tạo user không phải root.
* Tạo `/data/jobs` và `/data/cookies`.
* Đặt permission phù hợp.
* Chạy:

```bash
python -m app.main
```

Ưu tiên build có cache tốt:

1. Copy requirements và cài dependency trước.
2. Clone/cài gallery-dl.
3. Copy source app sau.
4. Không để Git metadata hoặc cache pip trong final image nếu không cần.

Có thể dùng build argument để pin commit gallery-dl:

```dockerfile
ARG GALLERY_DL_REF=master
```

README phải hướng dẫn cách đổi sang tag hoặc commit cụ thể để tránh build bị thay đổi ngoài ý muốn.

# 20. Docker Compose

Tạo `compose.yaml` theo Compose Specification hiện tại.

Service bot cần:

* `build: .`
* `restart: unless-stopped`
* Load `.env`.
* Mount volume hoặc bind mount cho `/data`.
* Healthcheck kiểm tra:

  * Python app import được.
  * `/data` writable.
  * `gallery-dl --version` chạy được.
* Logging rotation:

```yaml
logging:
  driver: json-file
  options:
    max-size: 10m
    max-file: "3"
```

* Security options:

```yaml
security_opt:
  - no-new-privileges:true
```

* Không publish port trong chế độ mặc định.
* Graceful stop đủ thời gian để process cleanup.

# 21. Biến môi trường

Tạo `.env.example` đầy đủ:

```env
BOT_TOKEN=
ALLOWED_USER_IDS=

DATA_DIR=/data
DOWNLOAD_SLEEP_RANGE=2-4
MAX_CONCURRENT_JOBS=1
MAX_QUEUE_SIZE=10

COOKIE_MAX_SIZE_MB=2
MAX_JOB_FILES=5000
MAX_JOB_TOTAL_GB=10
MIN_FREE_DISK_GB=2
STALE_JOB_HOURS=6

SEND_IMAGES_AS_DOCUMENT=false

TELEGRAM_API_BASE_URL=https://api.telegram.org
MAX_TELEGRAM_UPLOAD_MB=49

LOG_LEVEL=INFO
PROGRESS_UPDATE_SECONDS=10

TELEGRAM_API_ID=
TELEGRAM_API_HASH=
```

Config parser phải validate rõ ràng và fail fast nếu thiếu `BOT_TOKEN` hoặc `ALLOWED_USER_IDS`.

# 22. Xử lý lỗi

Phân loại lỗi thành thông báo dễ hiểu:

* Unsupported URL.
* Không có media.
* Cookie hết hạn hoặc thiếu đăng nhập.
* HTTP 429/rate limit.
* HTTP 403.
* Network timeout.
* DNS error.
* Telegram upload quá lớn.
* Hết dung lượng VPS.
* Job bị hủy.
* gallery-dl exit code khác 0.
* Cookie file sai định dạng.

Không gửi traceback cho người dùng Telegram.

Traceback chỉ được ghi log server và phải được redaction.

# 23. Test bắt buộc

Viết test bằng pytest cho:

1. URL localhost bị từ chối.
2. Private IP bị từ chối.
3. URL public hợp lệ được chấp nhận.
4. Cookie alias được map đúng.
5. Cookie binary bị từ chối.
6. Cookie lưu permission an toàn.
7. Path từ gallery-dl nằm ngoài job directory bị từ chối.
8. Symlink escape bị từ chối.
9. Parser chỉ nhận dòng có prefix `__GDL_FILE__`.
10. File được xóa sau khi sender báo thành công.
11. Job directory được cleanup khi exception.
12. `/cancel` dừng subprocess mock.
13. Cookie không bị xóa khi cleanup job.
14. Log không chứa BOT_TOKEN hoặc nội dung cookie.

Mock Telegram API và gallery-dl subprocess trong test. Test không được tải dữ liệu thật từ Instagram/Facebook/X.

# 24. README

README bằng tiếng Việt, bao gồm:

1. Yêu cầu VPS:

   * Docker Engine.
   * Docker Compose v2.
2. Tạo bot với BotFather.
3. Cách lấy Telegram user ID.
4. Copy `.env.example` thành `.env`.
5. Điền BOT_TOKEN và ALLOWED_USER_IDS.
6. Chạy:

```bash
docker compose up -d --build
```

7. Xem log:

```bash
docker compose logs -f bot
```

8. Update:

```bash
docker compose build --pull --no-cache
docker compose up -d
```

9. Backup cookie:

```bash
tar -czf cookies-backup.tar.gz data/cookies
```

10. Cảnh báo cookie là dữ liệu đăng nhập cực kỳ nhạy cảm.
11. Hướng dẫn export Netscape cookies.txt.
12. Cách gửi `ig.txt`, `fb.txt`, `x.txt`.
13. Cách dùng `/cancel`, `/status`, `/cookies`.
14. Giải thích giới hạn Telegram cloud.
15. Hướng dẫn tùy chọn Local Bot API Server cho file lớn.
16. Hướng dẫn pin phiên bản hoặc commit gallery-dl.
17. Khắc phục lỗi cookie hết hạn, HTTP 403, 429 và unsupported URL.
18. Lưu ý rằng website có thể thay đổi nên extractor không được bảo đảm hoạt động vĩnh viễn.

# 25. Tiêu chí nghiệm thu

Dự án chỉ được xem là hoàn thành khi:

* `docker compose up -d --build` chạy thành công.
* Bot nhận URL.
* gallery-dl bắt đầu tải.
* File đầu tiên được gửi trước khi profile tải xong toàn bộ.
* Mỗi file được xóa ngay sau upload thành công.
* Job directory biến mất sau khi job kết thúc.
* Cookie vẫn còn sau khi job kết thúc.
* `/cancel` dừng tải và cleanup.
* Bot không cho user ngoài allowlist sử dụng.
* Không có token hoặc cookie trong log.
* Container chạy non-root.
* Test chạy thành công.
* README có đủ lệnh triển khai.

# 26. Định dạng câu trả lời của bạn

Hãy thực hiện theo thứ tự:

1. Nêu ngắn gọn kiến trúc đã chọn.
2. In cây thư mục.
3. Cung cấp nội dung đầy đủ của từng file.
4. Không bỏ qua file bằng câu “tương tự” hoặc “phần còn lại”.
5. Không dùng pseudo-code.
6. Sau source code, cung cấp chính xác các lệnh triển khai VPS.
7. Cung cấp checklist test thủ công.
8. Tự rà soát các lỗi:

   * Async deadlock.
   * Process zombie.
   * Path traversal.
   * File bị xóa trước khi upload xong.
   * Cookie bị log.
   * Queue không kết thúc.
   * Cleanup chạy nhầm ngoài job directory.
9. Sửa các lỗi phát hiện được trước khi kết thúc câu trả lời.
10. Code phải chạy được, có type hints và xử lý exception đầy đủ.
