---
name: video-source-format
description: Проверка скачанного или полученного видео под монтаж — ffprobe (кодеки, ориентация, разрешение, звук), решение «нужна ли монтажная копия» и команда её сборки на macOS и Windows (NVENC или libx264) без перезаписи оригинала. Применять при «не открывается в монтажке», «тормозит на таймлайне», перед перекодировкой исходников. Выбор формата при скачивании (максимум, оригинал) — media-download.
---

# Исходник под монтаж

Граница: какой формат качать, решает `media-download` — берёт максимум и
оригинальную дорожку, разрешение ради H.264 не снижает. Здесь — проверка
уже полученного файла и, если нужно, отдельная монтажная копия. Оригинал
не трогать: копия — новый файл рядом (`<имя>-edit.mp4`).

## 1. Проверка ffprobe

```
ffprobe -v error -show_entries stream=codec_type,codec_name,width,height,r_frame_rate:stream_side_data=rotation:format=duration -of default=nw=1 FILE
```

Метаданные показывать текстом, не скриншотами. Оценка:

- **Ориентация.** Вертикаль — высота больше ширины; при `rotation=±90`
  стороны поменять местами. Несовпадение с ориентацией проекта — вопрос
  раскладки кадра, не дефект файла.
- **Разрешение** — по короткой стороне: ≥1080 — норма (4K тоже норма,
  исходник не уменьшать); 720–1079 — годится, но предупреди о растяжении;
  <720 — поищи источник лучше через `media-download`.
- **Видео**: `h264` или `hevc` — обычно открываются как есть. `vp9`, `av1` —
  зависят от версии монтажки и аппаратного декодера: проверь импорт и
  прокрутку таймлайна.
- **Звук**: `aac` — норма; `opus` и прочее многие монтажки не читают.
- HDR, альфа-канал, нестандартный цветовой профиль — сначала выбери формат,
  который их сохранит; команда ниже их не сохраняет.

## 2. Нужна ли копия

Не нужна, если монтажка открывает оригинал и таймлайн не тормозит:
перекодировка не добавляет качества, только поколение потерь. Если мешает
лишь контейнер (дорожки совместимы) — сначала `-c copy` в `.mp4`. Если
годен только один поток — его копируй (`-c:v copy` или `-c:a copy`),
перекодируй другой.

## 3. Энкодер по системе

| Система | Видео | Проверено |
|---|---|---|
| macOS | `-c:v h264_videotoolbox -b:v 20M` (или `hevc_videotoolbox -tag:v hvc1`); качественнее, но медленнее — libx264 | нет (только на Mac) |
| Windows с NVIDIA | `-c:v h264_nvenc -preset p7 -rc vbr -cq 19 -b:v 0` или `hevc_nvenc … -cq 21 -tag:v hvc1` | да, синтетика 2 с, ffmpeg 9.0 |
| Без GPU, любая | `-c:v libx264 -crf 16 -preset slow` | да |

Энкодер должен быть в сборке: `ffmpeg -hide_banner -encoders` (ищи
`nvenc`, `videotoolbox`). Наличие в списке не гарантирует драйвер —
сделай пробу на 2 с синтетики:

```
ffmpeg -hide_banner -v error -f lavfi -i testsrc2=size=1080x1920:rate=30:duration=2 -c:v h264_nvenc -f null -
```

Код 0 — энкодер рабочий; иначе бери libx264. Всегда добавляй
`-pix_fmt yuv420p -c:a aac -b:a 256k -movflags +faststart`.

## 4. Монтажная копия

Пишет во временный `*.part.mp4`, переименовывает только при коде 0,
переносит дату изменения оригинала, отказывается перезаписать готовую копию.

Windows (PowerShell 5.1):

```powershell
$in  = 'input.webm'
$out = [IO.Path]::ChangeExtension($in, $null).TrimEnd('.') + '-edit.mp4'
$tmp = "$out.part.mp4"
if (Test-Path -LiteralPath $out) { throw "exists: $out" }
ffmpeg -hide_banner -v error -y -i $in -map 0:v:0 -map '0:a:0?' `
  -c:v h264_nvenc -preset p7 -rc vbr -cq 19 -b:v 0 -pix_fmt yuv420p `
  -c:a aac -b:a 256k -movflags +faststart $tmp
if ($LASTEXITCODE -ne 0) { Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue; throw "ffmpeg exit $LASTEXITCODE" }
Move-Item -LiteralPath $tmp -Destination $out
(Get-Item -LiteralPath $out).LastWriteTime = (Get-Item -LiteralPath $in).LastWriteTime
```

macOS и Linux (sh):

```sh
in=input.webm; out="${in%.*}-edit.mp4"; tmp="$out.part.mp4"
[ -e "$out" ] && { echo "exists: $out" >&2; exit 1; }
ffmpeg -hide_banner -v error -y -i "$in" -map 0:v:0 -map '0:a:0?' \
  -c:v libx264 -crf 16 -preset slow -pix_fmt yuv420p \
  -c:a aac -b:a 256k -movflags +faststart "$tmp" \
  && mv "$tmp" "$out" && touch -r "$in" "$out" || { rm -f "$tmp"; exit 1; }
```

Энкодер подставь из таблицы. После сборки повтори проверку из п. 1 для
копии: кодеки, ориентация, разрешение, длительность совпадает с оригиналом.

## Справочные замеры (перепроверить)

От 25.09.2026, могли устареть — перед опорой на них перепроверь на
текущем ролике через `media-download check`:
- YouTube Shorts 1080×1920: H.264 ≈3000 кбит/с (HLS) и ≈2070, VP9 ≈1500,
  AV1 ≈660.
- TikTok отдавал только HEVC 1080p + AAC.

Формат исходников на итоговую заливку не влияет: уходит смонтированный
ролик, его формат задаётся экспортом из монтажки.
