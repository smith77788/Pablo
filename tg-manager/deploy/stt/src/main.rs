//! infragram-stt: локальное распознавание речи для Infragram на tinyasr.
//!
//! Звук никуда не уходит: процесс читает из stdin моно PCM 16 кГц (f32, little-endian), сам выбирает язык
//! среди разрешённых (tinylid), распознаёт (tinyasr, полный контекст, beam 4) и пишет одну строку JSON в stdout.
//! Сеть процессу не нужна вовсе. Каждый вызов — отдельный процесс: модель (~120 МБ ОЗУ) живёт только
//! на время распознавания, а падение распознавателя не роняет бота.
//!
//!   infragram-stt --models DIR [--langs ru,uk,en] [--threads N] < pcm.f32
//!   infragram-stt --models DIR --check        проверка готовности: модели читаются, языки на месте
//!
//! В DIR лежат распакованные asr.tzf, silero_vad.onnx и tinylid.bin.

use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Instant;

/// Больше 10 минут звука не принимаем: голосовые в продукте ограничены 3 минутами, остальное — ошибка вызова.
const MAX_SECONDS: usize = 600;
/// Ниже этой уверенности tinylid язык не выбирает: берётся первый из --langs.
const MIN_LANG_P: f32 = 0.4;

struct Args {
    models: PathBuf,
    langs: Vec<String>,
    threads: usize,
    check: bool,
}

fn parse() -> Result<Args, String> {
    let mut models = None;
    let mut langs = vec!["ru".to_string(), "uk".to_string(), "en".to_string()];
    let mut threads = 2usize;
    let mut check = false;
    let mut it = std::env::args().skip(1);
    while let Some(a) = it.next() {
        match a.as_str() {
            "--models" => models = it.next().map(PathBuf::from),
            "--langs" => {
                let v = it.next().ok_or("--langs без значения")?;
                langs = v.split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect();
            }
            "--threads" => {
                threads = it.next().and_then(|v| v.parse().ok()).ok_or("--threads: нужно число")?;
            }
            "--check" => check = true,
            other => return Err(format!("неизвестный аргумент: {other}")),
        }
    }
    let models = models.ok_or("нужен --models DIR")?;
    if langs.is_empty() {
        return Err("--langs пуст".into());
    }
    Ok(Args { models, langs, threads: threads.clamp(1, 8), check })
}

fn esc(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    o.push('"');
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o.push('"');
    o
}

fn fail(msg: &str) -> ExitCode {
    let _ = writeln!(std::io::stdout(), "{{\"error\":{}}}", esc(msg));
    ExitCode::from(2)
}

/// Слова в текст: пробел перед словом, кроме слов с join (иероглифы, слоги) и переводов строк.
fn join(words: &[tinyasr::Word]) -> String {
    let mut out = String::new();
    for w in words {
        if !out.is_empty() && !w.join && !out.ends_with('\n') && !w.text.starts_with('\n') {
            out.push(' ');
        }
        out.push_str(&w.text);
    }
    out.trim().to_string()
}

fn main() -> ExitCode {
    let args = match parse() {
        Ok(a) => a,
        Err(e) => return fail(&e),
    };
    let t0 = Instant::now();
    let mut models = match tinyasr::Models::load_file(args.models.join("asr.tzf"), args.models.join("silero_vad.onnx")) {
        Ok(m) => m,
        Err(e) => return fail(&format!("модель распознавания: {e}")),
    };
    models.set_threads(args.threads);
    let vad = match std::fs::read(args.models.join("silero_vad.onnx")) {
        Ok(v) => v,
        Err(_) => return fail("silero_vad.onnx не читается"),
    };
    let mut lid = match tinyasr::lid::Model::from_file(args.models.join("tinylid.bin")) {
        Ok(m) => m,
        Err(e) => return fail(&format!("модель языка: {e}")),
    };
    if let Err(e) = lid.set_vad(&vad) {
        return fail(&format!("VAD для языка: {e}"));
    }
    lid.set_threads(args.threads);
    let have: Vec<String> = models.langs().iter().map(|s| s.to_string()).collect();
    let missing: Vec<&String> =
        args.langs.iter().filter(|l| !have.iter().any(|h| h.eq_ignore_ascii_case(l))).collect();
    if !missing.is_empty() {
        return fail(&format!("в модели нет языков: {missing:?}; есть {have:?}"));
    }
    if args.check {
        let list: Vec<String> = have.iter().map(|s| esc(s)).collect();
        println!(
            "{{\"ok\":true,\"version\":{},\"langs\":[{}],\"load_ms\":{}}}",
            tinyasr::version(),
            list.join(","),
            t0.elapsed().as_millis()
        );
        return ExitCode::SUCCESS;
    }

    let mut raw = Vec::new();
    let limit = (MAX_SECONDS * tinyasr::SAMPLE_RATE as usize * 4) as u64;
    if std::io::stdin().take(limit + 4).read_to_end(&mut raw).is_err() {
        return fail("stdin не читается");
    }
    if raw.len() as u64 > limit {
        return fail("звук длиннее 10 минут");
    }
    if raw.len() % 4 != 0 {
        return fail("stdin: ожидается f32 little-endian");
    }
    let pcm: Vec<f32> = raw
        .chunks_exact(4)
        .map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]]))
        .map(|x| if x.is_finite() { x.clamp(-1.0, 1.0) } else { 0.0 })
        .collect();
    drop(raw);
    let seconds = pcm.len() as f32 / tinyasr::SAMPLE_RATE as f32;
    let cands: Vec<&str> = args.langs.iter().map(|s| s.as_str()).collect();
    // Язык неуверенный (p — доля среди разрешённых, остальное ушло в «другие») — значит речь ни на одном из
    // них уверенно не слышна; тогда распознаём на первом из списка, основном языке продукта, а не наугад.
    let (lang, p, speech) = match lid.detect(&pcm, &cands) {
        Some((l, p)) if p >= MIN_LANG_P => (l, p, true),
        Some((_, p)) => (args.langs[0].clone(), p, true),
        None => (args.langs[0].clone(), 0.0, false),
    };
    let mut text = String::new();
    if speech {
        let mut tr = match tinyasr::Transcription::new(&models, &lang, tinyasr::DEFAULT_BEAM) {
            Ok(t) => t,
            Err(e) => return fail(&e),
        };
        let mut words: Vec<tinyasr::Word> = Vec::new();
        for chunk in pcm.chunks(tinyasr::SAMPLE_RATE as usize) {
            tr.push(chunk);
            while let Some(piece) = tr.next() {
                words.extend(piece);
            }
        }
        tr.finish();
        for piece in tr.by_ref() {
            words.extend(piece);
        }
        text = join(&words);
    }
    println!(
        "{{\"text\":{},\"lang\":{},\"p\":{:.3},\"speech\":{},\"seconds\":{:.2},\"ms\":{}}}",
        esc(&text),
        esc(&lang),
        p,
        speech,
        seconds,
        t0.elapsed().as_millis()
    );
    ExitCode::SUCCESS
}
