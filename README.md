# weekly-paper-digest

Mỗi tuần tự động quét paper, blog/news, repo và model về **TTS và Voice AI** (TTS, Voice & Duplex, Speech LLM, Speech Understanding; ASR-only và AI agent bị loại) trên arXiv, Hugging Face, Papers with Code, GitHub, RSS blog và ISCA Archive. Với 30 ứng viên tốt nhất, tool **đọc full-text** để viết tóm tắt chi tiết bằng tiếng Việt và chấm điểm theo 5 tiêu chí, rồi xếp hạng ra top 10.

Digest được commit vào [`digests/`](digests/) dưới tên `YYYY-Www.md`. Dữ liệu có cấu trúc nằm ở [`data/`](data/). Web UI xem tại **https://minhhoang2705.github.io/weekly-paper-digest/**.

## Pipeline

```mermaid
flowchart LR
    S[arXiv · HF Papers · Papers with Code · HF Models · GitHub · RSS · ISCA] --> N[dedup + bỏ item đã đăng + keyword filter]
    N --> C{đã có phân tích?}
    C -- có --> T
    C -- chưa --> F[LLM triage trên abstract: đúng topic? + promise 1-5]
    B[ISCA backlog: N mục/tuần] --> R
    F --> R[shortlist 30]
    R --> X[full-text: PDF / arXiv HTML / bài gốc / README / model card]
    X --> W[1 lần đọc: tóm tắt chi tiết + chấm 5 tiêu chí → state/analyses/]
    W --> T[top 10 theo điểm có trọng số]
    T --> D[digests/*.md · data/*.json · state/]
    D --> UI[weekly-site → docs/ → GitHub Pages]
```

| Nguồn | Cách lấy |
|---|---|
| arXiv | `eess.AS`, `cs.SD` + các bài có từ khóa speech trong `cs.CL/cs.AI/cs.LG/cs.HC/cs.AR` (retry khi bị HTTP 429, tôn trọng `Retry-After`) |
| HF Daily Papers | từng ngày trong cửa sổ quét; lấy upvotes và link GitHub làm tín hiệu; ngày "found" là ngày được list, ngày "published" là ngày gốc trên arXiv |
| Papers with Code | mọi paper đăng trong cửa sổ quét (API `paperswithcode.co`), qua keyword filter; thêm tín hiệu repo code chính thức + số sao, HF artifacts, task |
| HF Models | model trending theo pipeline tag speech + model mới từ các tổ chức lab theo dõi (`watched_orgs`), tạo trong vòng 30 ngày; tự trích link Technical Report từ model card |
| GitHub | repo mới (≤30 ngày) có topic speech và ≥50 sao + repo mới và các bản GitHub Releases trong cửa sổ quét từ `watched_orgs`; tự trích link Technical Report từ README/release notes |
| RSS | blog của HF, Google, DeepMind, OpenAI, MSR, NVIDIA, AWS, Apple, Daily, ElevenLabs, PyTorch |
| ISCA Archive | quét mỗi volume hội nghị mới **đúng 1 lần** (ISCA ra bài theo đợt, không theo tuần); bài liên quan nhưng trượt shortlist vào backlog |

Cửa sổ quét là **10 ngày** (`lookback_days`): một tuần digest cộng 3 ngày gối đầu lên lần chạy trước, vì cửa sổ kết thúc đúng lúc chạy chứ không phải thứ Hai 01:00 UTC. Nhờ vậy lần chạy trễ (cron GitHub lệch giờ) hoặc chạy bù sau 2 ngày, kể cả khi lịch lệch thêm vài chục phút, không bỏ sót paper. Item đã đăng nằm trong `state/seen.json` và phân tích đã trả tiền nằm trong `state/analyses/`, nên phần gối đầu không bị lặp và không tốn thêm lượt phân tích (chỉ một ít lượt triage rẻ cho item chưa từng đăng). HF Models và GitHub vẫn lọc theo ngày tạo ≤30 ngày, nên mỗi item lưu hai ngày: `found` (lúc nguồn list nó trong cửa sổ quét, với HF Models/GitHub là lúc crawl) và `published` (ngày đăng/tạo gốc). UI hiện cả hai khi chúng khác nhau.

**Chấm điểm:** mỗi tiêu chí (novelty, credibility, technical, impact, evidence) được chấm 1–5 kèm lý do, **dựa trên full-text**. Trong cùng một lần gọi LLM, model viết phần phân tích trước rồi mới chấm điểm. Điểm tổng là trung bình có trọng số, quy về thang 0–100. Chỉ bước triage (lọc từ vài trăm xuống 30 ứng viên) dùng abstract. Nếu không lấy được full-text, item được chấm trên abstract, có ghi chú trong UI và cảnh báo trong digest. Chi phí LLM tỉ lệ với `shortlist_size`. Điểm bằng nhau được xếp theo độ hợp gu (chỉ khi mô hình gu đã bật, xem [Bình chọn và học gu](#bình-chọn-và-học-gu)), rồi popularity, rồi evidence, rồi id (cố định giữa các lần chạy) và hiển thị là hạng đồng hạng, ví dụ `=1`.

**Release trên GitHub.** Technical Report chỉ được dùng để đọc và chấm một release khi nó là report của chính release đó. Ngày của report được suy từ link, không tốn thêm request: arXiv lấy tháng từ id và tính từ ngày 1, link khác lấy ngày ghi trong đường dẫn. Report được coi là mới khi ra trước release không quá `release_report_max_age_days` ngày (mặc định 60) và ra sau không quá 31 ngày. Cách chọn:

- Link arXiv, dù nằm ở release notes hay README, luôn phải đạt quy tắc ngày.
- Link ngoài arXiv mà tác giả ghi trong release notes là report thì được tính, trừ khi ngày trong đường dẫn cho thấy nó cũ.
- Từ README chỉ tính link arXiv còn mới. Một model mới mà bài viết chỉ được link từ README được chấm theo release notes, nên có thể xếp thấp hơn.

Khi không có report mới, hoặc có nhưng không tải được, release được chấm theo change notes của chính nó (tải toàn văn từ GitHub, lỗi thì dùng đoạn trích đã lưu lúc crawl): README chỉ là tài liệu nền, model chấm không được đưa số sao và fork, và report cũ chỉ hiện trong digest Markdown dưới nhãn *Tài liệu nền, không phải report mới* (web UI không hiện link này). Release không được gộp với model trên Hugging Face, để report cũ và số sao của project không lẫn vào model mới.

## Cài đặt

```bash
uv sync
# điền GEMINI_API_KEY vào .env (file này không được commit)
uv run weekly-digest              # chạy đầy đủ, ghi digests/, data/ và state/
uv run weekly-digest --dry-run    # chỉ crawl + filter, không gọi LLM, không ghi file
uv run weekly-site                # build web UI tĩnh từ data/ vào docs/
uv run weekly-site --refresh-figures   # lấy thêm hình xem trước từ arXiv rồi build
uv run weekly-preferences --evaluate   # mô hình gu có đoán phiếu tốt hơn điểm tổng không
python3 -m http.server -d docs 8000   # xem UI ở http://localhost:8000
uv run pytest -q
```

## Web UI

`weekly-site` đọc `data/*.json` rồi build một site tĩnh (Jinja2, không cần Node) vào `docs/`. GitHub Pages phục vụ site này từ nhánh `main`, thư mục `/docs`.

- **Dashboard:** top 10 của tuần mới nhất, kèm thống kê crawl và cảnh báo. Khi mô hình gu đã bật có thêm mục *Hợp với anh*.
- **Research Feed:** toàn bộ 30 item đã phân tích mỗi tuần; tìm kiếm, lọc theo topic/loại, sắp xếp theo điểm, ngày hoặc *Hợp với anh*.
- **Vote (`vote.html`):** trang chấm mù, không hiện điểm, hạng hay độ hợp gu.
- **Paper detail:** Summary, Auto Analysis (thu gọn / *Full analysis*), card Ranking với radar 5 tiêu chí, lý do từng tiêu chí, strengths/weaknesses/context.
- **Digest:** lưu trữ theo tuần, có link sang bản Markdown và mục *Bài liên quan chưa đọc kỹ*.
- **Settings:** xem (chỉ đọc) nội dung `config.yaml`.
- **Podcast (`podcast.html`):** chỉ có khi đã có tập (xem [Podcast](#podcast)).
- **Trends, Research Graph, Compare:** xu hướng theo tuần, đồ thị liên kết giữa các item và bảng so sánh tối đa 3 item. *Research Agent* chưa làm và không hiện trên thanh điều hướng.

Radar dùng thang 1–5 như lúc chấm điểm. *Ranking score* là điểm tổng có trọng số, thang 0–100.

### Hình xem trước

Với item arXiv, trang chi tiết hiện tối đa 3 hình đầu (kèm chú thích) ngay dưới *Key takeaway*, và thẻ top 10 ở Dashboard có một hình nhỏ. Bấm vào hình mở bài trên arXiv. Site **chỉ dẫn link ảnh tới arXiv, không chép ảnh vào repo**, vì nhiều bài dùng giấy phép không cho đăng lại.

- Danh sách hình nằm trong `state/figures.json`. Chỉ `weekly-site --refresh-figures` mới gọi mạng; build thường và `reader-votes.yml` đọc cache.
- Nguồn là bản HTML của arXiv (`arxiv.org/html/<id>`). Mỗi request cách nhau 15 giây theo `Crawl-delay` trong `robots.txt`; một lần refresh tự dừng sau 20 phút, phần còn lại để lần sau.
- Bài chưa có HTML (404, chuyển về trang abstract hoặc trang "No HTML" của arXiv) được thử lại trong 4 tuần rồi thôi.
- Tải lỗi không phải là câu trả lời về bài: mất mạng, trang bị cắt cụt, trang bảo trì hay chặn bot được ghi `failed` / `failed_at` và thử lại mãi, sau các bài chưa thử. Hình đã có không bị đổi; 5 lỗi liên tiếp thì dừng refresh.
- Một trang (kể cả chuyển hướng) được tải tối đa 60 giây và không quá thời gian còn lại của lần refresh. Một lần đọc hay kết nối đang treo vẫn chạy đến hết timeout của nó (15 giây / 10 giây mỗi địa chỉ). Trong workflow, nếu refresh treo hay lỗi quá 25 phút thì nó bị dừng và site được build từ cache, để lượt digest không bị mất.
- Hình vẽ bằng TikZ được arXiv nhúng thẳng vào trang nên không có URL để dẫn: những hình này không xuất hiện.
- Muốn lấy lại một bài (ví dụ bài có bản arXiv mới) thì xóa mục của nó trong `state/figures.json` rồi chạy lại với `--refresh-figures`.

## Bình chọn và học gu

**Bình chọn.** Thẻ item ở Dashboard, Digest, Feed, trang chi tiết và trang Vote có hai nút 👍 / 👎; bấm lại nút đang chọn để rút phiếu. Phiếu nằm trong trình duyệt (`localStorage`) cho tới khi bấm **Gửi N bình chọn**: nút này mở sẵn một issue GitHub tên `reader-votes`, và anh phải bấm *Submit* trên GitHub. Một phiếu chỉ được coi là đã gửi khi bản site được build lại có chứa nó; trước đó nó vẫn nằm trong danh sách chờ. Mỗi issue chở tối đa 100 phiếu (giới hạn độ dài URL), phần còn lại gửi ở lần bấm sau. Khi mọi phiếu đã nằm trong một issue mà site chưa nhận, nút đổi thành **Gửi lại N bình chọn**; bấm nhiều lần sẽ đi hết các phiếu.

**Trang chấm mù** (`vote.html`) giấu điểm và hạng để phiếu không bị chúng dẫn dắt. Nó có hai bộ: *Bộ khởi đầu* gồm 40 item trải đều theo topic và dải điểm (cố định trong `state/vote-starter.json`), và bộ của tuần mới nhất gồm top 10, vài item đã phân tích ngoài top và vài bài chưa đọc kỹ, trộn lẫn. **Hãy chấm ở `vote.html` trước khi đọc digest của tuần đó.** Đã thấy điểm hay hạng thì phiếu dễ đi theo điểm, làm phép so sánh giữa độ hợp gu và điểm tổng bị lệch. Vì vậy phiếu được ghi kèm nguồn: một item chỉ được coi là *mù* khi mọi lần chấm nó đều ở `vote.html`; đã chấm ở trang có điểm một lần (kể cả rút phiếu) thì không mù nữa. Phiếu không mù vẫn dùng để huấn luyện, chỉ không dùng để đánh giá. Riêng phiếu ở trang có điểm bị rút trước khi gửi thì chỉ trình duyệt đó nhớ, vì nó không bao giờ tới `state/votes.json`.

**Ingest.** Workflow [`.github/workflows/reader-votes.yml`](.github/workflows/reader-votes.yml) chạy khi chủ repo mở issue `reader-votes`: `weekly-votes` ghi phiếu vào `state/votes.json`, build lại site, push, rồi mới đóng issue. Repo là public nên issue được coi là dữ liệu không tin cậy: chỉ đọc issue của chủ repo, đúng tiêu đề, chỉ nhận dòng dạng `+id`, `-id`, `~id` (rút phiếu), có thể thêm `*` ở đầu (phiếu mù), với id đã có trong `data/`. Issue không có dòng hợp lệ nào được để mở. Nếu workflow lỗi, chạy lại bằng `gh workflow run reader-votes.yml`: nó đọc mọi issue đang mở.

**Mô hình gu.** TF-IDF trên tiêu đề + abstract rồi logistic regression; item chưa chấm được tính là mẫu âm yếu. Chỉ bật khi có ít nhất **15 phiếu 👍 và 5 phiếu 👎**; dưới ngưỡng này thứ tự y như khi không có phiếu. Điểm 5 tiêu chí và điểm tổng **không bao giờ đổi**; độ hợp gu chỉ phá thế hòa:

- top 10: điểm tổng → độ hợp gu → popularity → evidence → id;
- shortlist 30: `promise` → độ hợp gu → popularity → id, trong đó 5 chỗ vẫn lấy theo thứ tự cũ để mô hình không thu hẹp dần những gì được đọc;
- site: mục *Hợp với anh* (item của tuần mới nhất ngoài top 10, chưa bị 👎), kiểu sắp xếp cùng tên ở Feed và thứ tự các bài chưa đọc kỹ.

**Bài chưa đọc kỹ.** Item qua được triage nhưng không được phân tích (trượt shortlist hoặc phân tích lỗi) được lưu vào `unread` của `data/<tuần>.json` để vẫn đọc, chấm và học được. Backfill gộp danh sách này và bỏ những mục đã được phân tích.

**Giữ hay bỏ mô hình.** `uv run weekly-preferences --evaluate` chỉ in kết luận, không tự tắt gì. Nó giữ lại từng tuần một, train trên mọi phiếu còn lại và so trên **phiếu mù** của tuần đó (chỉ item đã phân tích, vì cần điểm tổng để so). Tuần chỉ có 👍 hoặc chỉ có 👎 không so được nên bị bỏ. Cần ít nhất **60 phiếu thực sự được so, trong đó 15 phiếu 👎, từ ít nhất 4 tuần**; chưa đủ thì in `not enough votes` kèm số phiếu đã tính và đã bỏ. Đủ rồi thì so AUC (xác suất xếp một bài được 👍 trên một bài bị 👎 cùng tuần) của độ hợp gu với AUC của điểm tổng:

- `remove`: AUC của độ hợp gu dưới 0.65 hoặc không hơn điểm tổng;
- `keep`: đạt hai điều trên và khoảng tin cậy 90% của hiệu hai AUC nằm trên 0 (bootstrap: lấy lại các tuần, rồi lấy lại phiếu trong mỗi tuần);
- `unclear`: còn lại, gom thêm 4 tuần.

## Podcast

**Tập tự động đang tắt** (`podcast.enabled: false`) vì chưa có bước nào nghe lại audio trước khi đăng. Khi tắt, job hằng ngày không gọi API trả tiền và không ghi lượt thử; tập đã có trong `podcasts/` vẫn hiện trên site và trong `podcast.xml`. Đặt `enabled: true` khi đã có bước nghe lại. Chạy tay ở máy vẫn dựng được tập dù đang tắt.

Khi bật, mỗi tuần có digest có thêm một tập tiếng Việt, nhắm khoảng 12 phút (lời thoại ngoài 11,3–12,7 phút bị viết lại một lượt; sau lượt đó chỉ bị loại vì độ dài khi ngoài 10–15 phút, hoặc có đoạn gần như rỗng hay dài quá gấp đôi mức nhắm, còn lệch mức nhắm thì chỉ in cảnh báo): người dẫn và chuyên gia bàn về top 10, hạng 1–5 nói kỹ, hạng 6–10 nói lướt. **Cả hai giọng đều do AI tạo**; lời mở đầu (chương trình tự chèn) và trang podcast nói rõ điều đó. Đầu vào chỉ là bản tóm tắt đã lưu trong `data/<tuần>.json`; podcast không bao giờ sửa digest.

**Các bước** (`src/weekly_paper_digest/podcast/`):

1. **Viết.** `gemini-4-neon` điền một response schema có đúng một trường bắt buộc cho mỗi đoạn (mở đầu và từng mục), nên không thể thiếu hay đảo thứ tự. Release (model, repo, blog) phải được gọi đúng là release, không phải bài báo.
2. **Kiểm bằng code.** Mọi con số và tên có chữ số phải có trong tóm tắt của đúng mục, số viết kiểu Việt (`4,57`; `4.57` là lỗi phải viết lại, còn tên phiên bản như `v1.5` hay `bản 0.8` giữ dấu chấm; `1.020` chỉ được hiểu là một nghìn không trăm hai mươi khi tóm tắt có từ chỉ số đếm đứng cạnh, như `câu` hay `tokens`; dấu gạch giữa hai số chỉ là khoảng khi số sau không nhỏ hơn số trước, còn ngày tháng và mức thay đổi phải viết bằng chữ); không Markdown, ký hiệu, URL, `<...>` hay `|...|` (model TTS hiểu chúng là chỉ dẫn diễn); cả người dẫn và chuyên gia đều nói; độ dài từng đoạn và cả tập nằm trong khoảng.
3. **Kiểm bằng LLM.** Code không bắt được số đúng gắn sai điều kiện, nên một lượt riêng đối chiếu từng khẳng định với tóm tắt, soi riêng nhân và quả, giai đoạn thử (mô phỏng hay phần cứng thật), checkpoint, và cả hệ thống hay chỉ một phần. Lỗi từ bước 2 và lỗi nặng từ bước 3 đi vào **một** lượt viết lại, chỉ cho các đoạn bị lỗi. Còn lỗi thì hôm đó không có tập.
4. **Đọc.** Mỗi đoạn một lần gọi `gemini-3.8-flash-tts` (API `v1beta`). Dấu gạch nối giữa hai từ và trong tên model được đổi thành khoảng trắng trước khi đọc. Số liệu cũng được code viết thành chữ (`35 tỷ` thành "ba mươi lăm tỷ", `1,448` thành "một phẩy bốn bốn tám") vì giọng từng đọc sai chữ số; chữ số thuộc tên (`Qwen3.5-4B`, `B200`, `v1.5`, `ACI 2`) giữ nguyên. Khoảng như `10ms-20ms` được đọc là "mười đến hai mươi mili giây". Lời thoại vẫn giữ chữ số. Không có bước tự động nào nghe lại audio để bắt từ đọc sai. Đoạn có thời lượng lệch khỏi 0,75–1,35 lần dự kiến (bị cụt hoặc lặp), gần như câm, hoặc im quá 4 giây liền được đọc lại, tối đa 3 lần. SDK không tự gửi lại request nào của podcast, nên mỗi request đều được đếm tiền; timeout, 408 và 504 được tính như đã trả.
5. **Ghép.** Đưa các đoạn về cùng độ to của giọng nói (đo bỏ qua khoảng lặng, đỉnh không quá -1 dBFS), kể cả đoạn lấy từ cache, rồi nối, tính mốc thời gian, cân cả tập về -19 LUFS và xuất MP3 mono 64 kbps (đỉnh thực đặt ở -2 dBTP vì nén MP3 đẩy đỉnh lên thêm tới 0,7 dB, để file phát hành không quá -1,5 dBTP).

**Lưu ở đâu.** MP3 và bản ghi JSON nằm trên GitHub Release `podcast-<tuần>` (tạo dạng nháp, tải lên, kiểm trạng thái và kích thước từng file, rồi mới công bố); repo chỉ giữ `podcasts/<tuần>.json` (link, mốc thời gian, lời thoại, token và chi phí ước tính). Link audio là dữ liệu trong file đó. Muốn chuyển file đi nơi khác thì thêm địa chỉ https mới vào `podcast.audio_base_urls` rồi sửa `audio.url` thành `<địa chỉ>/podcast-<tuần>/podcast-<tuần>.mp3`. File `podcasts/<tuần>.json` sai kiểu hoặc sai link bị bỏ qua kèm cảnh báo, phần còn lại của site vẫn build. GitHub trả file release dưới dạng `application/octet-stream`; Brave phát được, còn điện thoại và ứng dụng podcast chưa được thử.

**Trên site:** `podcast.html` (trình phát, mục lục bấm để nhảy, lời thoại), `podcast/<tuần>.html` cho từng tập, trình phát tập mới nhất ở trang chủ, và `podcast.xml` (kèm ảnh bìa `site/podcast-cover.jpg`) để thêm vào ứng dụng podcast. Chưa có tập nào thì không trang nào trong số này được tạo.

**Trong workflow.** Job `podcast` của `weekly-digest.yml` chỉ chạy khi job digest thành công (kể cả khi tuần đó đã build từ trước) và tuần đó chưa có `podcasts/<tuần>.json`; không chạy cho dry run và backfill. Ngày nào tuần đó chưa có tập thì job thử lại, **tối đa `podcast.max_attempts_per_week` lần mỗi tuần**. Lượt thử được ghi vào `state/podcast_attempts.json` và push **trước** khi gọi API trả tiền; push lỗi thì không build và không mất lượt. Build lỗi thì chỉ file đó được commit, không build lại `docs/`. Mỗi lần chạy không vượt `podcast.max_usd_per_run` USD, tính theo giá trong `podcast/cost.py` (giá TTS tăng gấp đôi từ 2027-01-01 đã nằm trong bảng). Nếu lần trước đã tải đủ file lên release nhưng chết trước khi commit thì lần sau chỉ tải bản ghi về, không tốn thêm tiền.

**Chạy ở máy** (không upload, không commit gì):

```bash
uv run --group podcast weekly-podcast --week 2026-W52                  # ra podcast-out/2026-W52/
uv run --group podcast weekly-podcast --week 2026-W52 --script-only    # dừng sau lời thoại đã kiểm
uv run --group podcast weekly-podcast --week 2026-W52 --segment item_01  # chỉ đọc một đoạn
uv run --group podcast weekly-podcast --week 2026-W52 --max-usd 1.5      # trần chi phí riêng cho lần chạy
uv run --group podcast weekly-podcast --week 2026-W53 --deep 2,3,4,5,6   # tự chọn hạng nào nói kỹ
uv run --group podcast pytest                                           # gồm cả test xuất MP3
```

Nhóm `podcast` cài `imageio-ffmpeg` (ffmpeg đóng gói sẵn), không cần cài ffmpeg vào máy. Lời thoại và các đoạn đã đọc được giữ trong thư mục làm việc, nên chạy lại sau lỗi không trả tiền lần hai. Khi đang viết, câu trả lời của từng lượt (nháp, kiểm, viết lại, kiểm lại) được giữ trong `script-steps/`; lần chạy đứt giữa chừng sẽ chạy tiếp từ đó, còn script đã xong hoặc bị loại thì thư mục này được xóa. Chỉ lượt bị đứt là phải gọi (và có thể trả tiền) lại. Chi phí của mọi lượt đã trả, kể cả lượt bị đứt, được giữ cạnh câu trả lời (và cạnh file âm thanh), nên `cost` của tập vẫn gồm đủ và không tính trùng.

`--deep` chọn những hạng (trong top 10) được nói kỹ; các mục còn lại nói lướt. Mục nói kỹ được nghe trước, mục lướt sau, mỗi nhóm theo thứ tự hạng; trang, mục lục và feed theo đúng thứ tự đó. Không có `--deep` thì hạng 1–5 nói kỹ như cũ. **Mọi lần chạy lại của cùng một tập phải ghi lại đúng `--deep`**: thiếu nó, lời thoại đã lưu không còn khớp nên bị viết lại (tốn tiền) và ghi đè `script.json`.

**Muốn làm lại một tập** (ví dụ sau khi `force` build lại digest): xóa `podcasts/<tuần>.json` **và** release `podcast-<tuần>`; nếu tuần đó đã hết lượt thì xóa cả mục của nó trong `state/podcast_attempts.json`.

## Chạy định kỳ bằng GitHub Actions

Workflow [`.github/workflows/weekly-digest.yml`](.github/workflows/weekly-digest.yml) thay cron của máy chủ cũ. Nó chạy hoàn toàn trên runner của GitHub, không cần máy nào khác.

- **Lịch:** `17 1 * * *` (UTC), tức 08:17 Asia/Saigon mỗi ngày (lệch khỏi phút `:00` vì GitHub trễ lịch nhiều nhất ở đầu giờ). Mỗi tuần ISO (tính theo UTC, cùng quy tắc với `iso_week()` trong code) chỉ build digest **một lần**: nếu `digests/<tuần>.md` đã có thì các ngày sau bỏ qua ngay; nếu thứ Hai lỗi thì hôm sau tự thử lại. Lịch cron chỉ chạy khi workflow nằm trên nhánh mặc định `main`.
- **Các bước:** cài Python (theo `.python-version`) và uv, `uv sync --frozen`, `weekly-digest`, `weekly-site --refresh-figures`, rồi commit `digests data docs state/seen.json state/isca_backlog.json state/analyses state/citations.json state/figures.json state/votes.json` (chỉ các đường dẫn này) bằng tài khoản `github-actions[bot]` và push lên `main`. Các thư mục backup cũ trong `state/` không bao giờ được stage.
- **Không chạy chồng:** workflow này và `reader-votes.yml` dùng chung nhóm `concurrency` `weekly-digest` với `queue: max`, nên chúng không bao giờ chạy song song và một lần gửi phiếu không hủy mất lần digest đang chờ; job digest có timeout 90 phút. Job `podcast` cùng workflow nên cùng nhóm, có timeout riêng 45 phút và chạy sau job digest (xem [Podcast](#podcast)).
- **Quyền:** `contents: write` để push digest, và `pages: write` để yêu cầu GitHub Pages build lại sau khi push. Lý do: tài liệu GitHub nêu rõ commit push bằng `GITHUB_TOKEN` **không** tự kích hoạt Pages build, nên bước cuối gọi API `POST /pages/builds`. Bước này **làm job đỏ nếu lỗi** (digest đã được push trước đó) để chủ repo biết site chưa cập nhật; nhật ký của bước in phản hồi của GitHub (`"status": "queued"` khi thành công). Ngày hôm sau workflow bỏ qua tuần đã build nên sẽ không tự thử lại: xử lý bằng cách đọc lỗi rồi chạy tay `gh api --method POST repos/minhhoang2705/weekly-paper-digest/pages/builds`.
- **Dry run:** chạy được từ nhánh bất kỳ; không nhận `GEMINI_API_KEY`, không nhận `GITHUB_TOKEN` và không lưu token ghi trong checkout (nên GitHub Search bị giới hạn 10 request/phút và chạy chậm hơn). Lần chạy thật chỉ chạy được từ `main`.

### Chuyển từ máy chủ cũ sang Actions (làm đúng thứ tự)

1. **Thêm secret `GEMINI_API_KEY`** (mục dưới) trước khi merge workflow, để lần chạy theo lịch đầu tiên không thiếu khóa.
2. **Merge PR #2**, rồi kiểm tra PR của workflow (PR #3) đã tự đổi base sang `main`.
3. **Merge PR #3.** Lịch cron và `workflow_dispatch` chỉ được đăng ký khi workflow nằm trên `main`.
4. **Chạy thử:** `gh workflow run weekly-digest.yml -f dry_run=true`, đợi xanh và đọc log: các nguồn (đặc biệt `paperswithcode.co`) phải crawl được từ runner. Chưa tốn quota LLM, chưa ghi gì.
5. **Tắt máy chủ cũ trước khi chạy thật:** xóa hoặc comment **cả hai** dòng crontab (`0 8 * * *` và `@reboot`), hoặc tắt hẳn máy. Nếu hai bên chạy cùng lúc thì trả tiền LLM hai lần và đụng nhau khi push `main`. Máy cũ không cần `git pull` nữa. Bước này phải xong trước thứ Hai đầu tiên mà lịch Actions chạy thật.
6. **Chạy thật một lần:** `gh workflow run weekly-digest.yml`. Kiểm tra: có commit của `github-actions[bot]` trên `main`; bước "Ask GitHub Pages to rebuild" xanh và in `"status": "queued"`; trang https://minhhoang2705.github.io/weekly-paper-digest/ được cập nhật. Đây là lúc xác nhận khóa dùng được `gemini-3.5-flash-lite` và `gemini-4-neon`.
7. **Hôm sau** xem lần chạy theo lịch: phải bỏ qua với thông báo `already built`.

### Secret cần thiết

Thêm một lần: **Settings → Secrets and variables → Actions → New repository secret**, tên `GEMINI_API_KEY`, giá trị là khóa Gemini. `GITHUB_TOKEN` do GitHub cấp tự động (dùng cho GitHub Search, hạn mức 30 request/phút). Nếu thiếu `GEMINI_API_KEY`, lần chạy thật sẽ dừng ngay với thông báo rõ ràng (dry run không cần khóa). Khóa không bao giờ được ghi vào file hay log.

### Chạy tay

Tab **Actions → Weekly digest → Run workflow** (chọn nhánh `main`), hoặc bằng CLI:

```bash
gh workflow run weekly-digest.yml -f dry_run=true     # chỉ crawl + filter, không gọi LLM, không ghi gì
gh workflow run weekly-digest.yml                     # build tuần hiện tại (bỏ qua nếu đã có digest)
gh workflow run weekly-digest.yml -f force=true       # build lại tuần hiện tại, thay digest cũ
```

### Backfill một tuần bằng workflow

```bash
gh workflow run weekly-digest.yml -f week=2026-W48 -f dry_run=true   # xem trước
gh workflow run weekly-digest.yml -f week=2026-W48                   # chạy thật
```

Input `week` chạy `weekly-digest --week <tuần>`: gộp vào digest của tuần đó theo đúng quy tắc backfill bên dưới (không ghi đè, không bỏ qua dù digest đã có) rồi build site và push. Cần các ngày khác hoặc chỉ một nguồn (`--since`, `--until`, `--only`) thì chạy lệnh local như mục "Backfill" dưới đây.

`scripts/run-weekly.sh` vẫn dùng được để chạy cả quy trình trên máy local (`FORCE=1 scripts/run-weekly.sh` để build lại tuần hiện tại); nó không còn là cron của hệ thống.

### Nguồn lỗi và crawl bù

Khi một nguồn có cửa sổ ngày bị lỗi (arXiv sau khi đã retry HTTP 429, HF Daily Papers, Papers with Code, hoặc từng feed RSS riêng lẻ), lần chạy ghi cửa sổ bị lỡ vào `state/seen.json` (`source_gaps`). Lần chạy sau lùi điểm bắt đầu của đúng nguồn (hoặc đúng feed) đó về mốc bị lỡ (tối đa 60 ngày), bỏ qua các item đã đăng ở digest trước, rồi xóa ghi nhận khi nguồn crawl thành công. Một feed RSS chết lâu ngày không làm các feed khỏe phải quét lùi. Nếu arXiv bị cắt bởi `max_results` khi bài cũ nhất vẫn nằm trong cửa sổ, lần chạy báo lỗi một phần và giữ ghi nhận thay vì coi là đã đủ. GitHub, HF Models và ISCA không có cửa sổ ngày nên không dùng cơ chế này.

### Backfill một tuần hoặc một khoảng ngày theo yêu cầu

```bash
uv run weekly-digest --dry-run --week 2026-W48   # xem trước ứng viên: không gọi LLM, không ghi file
uv run weekly-digest --week 2026-W48             # chạy thật: gộp vào tuần 2026-W48 đã có
uv run weekly-site
```

- `--week 2026-W48` lấy đúng cửa sổ của lần chạy cron tuần đó: `2026-11-16T01:00Z → 2026-11-23T01:00Z` (thứ Hai 08:00 Asia/Saigon, 7 ngày). Có thể thay bằng `--since 2026-11-16T01:00 --until 2026-11-23T01:00` (ngày `YYYY-MM-DD` hoặc timestamp ISO; không có múi giờ nghĩa là UTC). Tuần của digest là tuần ISO chứa `--until`, hoặc đúng giá trị `--week`. Nếu chỉ có `--until`, `--since` được tính lùi từ `--until` theo `lookback_days`.
- `--week` còn phủ cả cửa sổ mà lần chạy cron của tuần đó đã ghi trong `data/<tuần>.json` (đồng hồ cron thường lệch vài giây sau thứ Hai 01:00), nên các gap mà lần chạy đó để lại được xóa. `--since/--until` luôn giữ đúng như đã nhập.
- Item đã nằm trong **bất kỳ tuần nào khác** (kể cả khi không vào top 10 của tuần đó) bị bỏ qua, vì site chỉ hiển thị bản của tuần mới nhất; tránh trùng hai bản và tránh phân tích lại. Số lượng được ghi ở thống kê `bỏ qua (đã có ở tuần khác)`.
- Chỉ crawl nguồn có cửa sổ ngày (`arxiv`, `hf_papers`, `paperswithcode`, `rss`); dùng `--only arxiv` để thu hẹp. Repo GitHub, model HF và ISCA không crawl lại.
- **Không bao giờ ghi đè.** Nếu `data/<tuần>.json` đã có, các item cũ (kể cả repo, model, ISCA) được giữ nguyên cùng phân tích. Chỉ item mới, chưa có trong tuần, được triage và phân tích. Sau đó toàn bộ được xếp hạng lại; `digests/<tuần>.md` được dựng lại với đúng model và trọng số của tuần đó; `state/seen.json` chỉ được thêm các mục top mới (không xóa mục nào đã đăng); thống kê crawl của nguồn vừa quét được thay bằng số mới, số item triage/phân tích được cộng thêm, các số còn lại của phễu giữ nguyên. Chạy lại cùng lệnh không làm phình số liệu. Nếu có digest mà thiếu file data thì lệnh dừng.
- Backfill không bao giờ ghi `source_gaps`; nó chỉ xóa gap mà cửa sổ của nó phủ trọn.
- Lệnh không tự commit; xem lại `git diff` rồi commit `digests state data docs`.

Chạy local: đặt `GITHUB_TOKEN` trong `.env` (hoặc để `scripts/run-weekly.sh` lấy từ `gh auth token`) để GitHub Search API dùng hạn mức 30 request/phút thay vì 10.

## Tùy chỉnh

Mọi tham số nằm trong [`config.yaml`](config.yaml): cửa sổ quét, `top_k`, trọng số, mô tả topic, keyword, model Gemini cho từng bước, danh sách RSS và bật/tắt từng nguồn.

Thư mục `state/` (được commit):

- `seen.json`: các item đã đăng để tuần sau không lặp, kèm `source_gaps` để crawl bù. Chạy lại trong **cùng tuần** sẽ thay toàn bộ danh sách đã đăng của tuần đó bằng top mới; backfill chỉ thêm vào, không xóa mục cũ.
- `votes.json`: phiếu 👍/👎 đã ingest, theo id item (kèm số issue, thời điểm và cờ `blind`).
- `vote-starter.json`: 40 id của bộ chấm khởi đầu. Xóa file thì site tự chọn lại từ kho hiện có.
- `figures.json`: URL, chú thích và kích thước hình xem trước theo id arXiv (xem [Hình xem trước](#hình-xem-trước)).
- `podcast_attempts.json`: số lượt đã thử và chi phí mỗi lượt của podcast, theo tuần (xem [Podcast](#podcast)).
- `analyses/`: mỗi phân tích full-text đã trả tiền, theo id item. Item quay lại tuần sau (ví dụ repo/model còn trong cửa sổ 30 ngày) dùng lại phân tích và điểm cũ, không tốn thêm, không chiếm chỗ shortlist, và vẫn có thể vào top. Chạy lại cùng tuần cũng dùng lại phân tích của tuần đó. Muốn chấm lại một item thì xóa file của nó.
- `isca_backlog.json`: bài ISCA đúng topic nhưng trượt shortlist. Mỗi tuần, `isca.backlog_per_week` bài có promise cao nhất được đưa lại vào vòng shortlist, mỗi bài một lần.

Model HF và repo GitHub (kể cả `gh-release`) của cùng một project được gộp khi trùng tên repo và owner liên quan (`oruk` / `Oruk-AI`) hoặc model card link đúng repo đó. Ngoài ra, model/repo có link Technical Report (arXiv, PDF, blog/project page) hoặc trùng repo code chính thức trong cùng đợt crawl sẽ được gộp vào paper/blog gốc (giữ đủ link `[Report]`, `[Code]`, `[Model]`, `[Model 2]` và ghi nhận ID đã gộp vào `state/seen.json` để tránh lặp ở tuần sau). Khi đọc full-text, paper không có PDF sẽ fallback sang HTML/report/README chính thức; model/repo có gắn Technical Report sẽ đọc kèm PDF/HTML của report cùng với model card/README.
