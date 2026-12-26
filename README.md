# The-Leapers/.github

The Leapers ve xLab'ın ortak kaynak reposu (ITD-025). Buradaki kurallar iki org'a (The-Leapers, xLab-London) aynı biçimde uygulanır.

| Yol | Ne | Karar |
|---|---|---|
| `agents/core.md` | Bütün repoların `AGENTS.md`'sine kopyalanan ortak agent çekirdeği | ITD-032 |
| `templates/AGENTS.md`, `templates/CLAUDE.md` | Yeni ve mevcut repolar için şablon | ITD-032 |
| `.github/workflows/test-node.yml` | Node repolarının ortak PR kontrolleri; tek zorunlu kontrol `ci` | ITD-075, ITD-076, ITD-078 |
| `.github/workflows/test-python.yml` | Python repolarının ortak PR kontrolleri: uv, ruff, pyright, pytest | KR-009 |
| `.github/workflows/scope.yml` | İkisinin ortak kapı kararı, PR başlığı ve secret taraması; doğrudan çağrılmaz | ITD-078 |
| `.github/workflows/image-release.yml` | İmajı bir kez üretir, tarar, `main`'de GHCR'ye koyar, digest verir | KR-005 |
| `.github/workflows/deploy-compose.yml` | Digest'i zorunlu komutlu SSH ile sunucuya çıkarır; geri dönüş eski digest'le aynı çağrıdır | KR-005 |
| `templates/ci.yml`, `templates/ci-python.yml` | Ortak kontrolleri çağıran `ci.yml` örneği | ITD-076 |

Kurallar ve gerekçeleri: The-Leapers/engineering-playbook (Bölüm 9, ITD-006, ITD-032). Bu repoya her değişiklik PR ile gelir; `agents/` R2'dir, Tech Lead approval'ı ister.

## Çekirdeği bir repoya koymak

1. `templates/AGENTS.md`'yi reponun köküne kopyala; mevcut AGENTS.md varsa yalnız işaretli bloğu başlık satırının hemen altına ekle.
2. `agents/core.md`'de `<!-- core:start -->` ile `<!-- core:end -->` arasındaki metni `ortak-cekirdek:basla` ve `ortak-cekirdek:bitir` işaretlerinin arasına koy.
3. `CLAUDE.md` yalnız `@AGENTS.md` satırını içerir. `.cursorrules` silinir; `.cursor/rules/*.mdc` yalnız klasöre özel kural tutar ve AGENTS.md'ye atıf verir.

Senkronizasyon workflow'u ve `agents-md-check` henüz yok (ITD-032, Yapılacaklar 4); o zamana kadar blok elle kopyalanır.


## Ortak CI'ı bir repoya koymak

1. `package.json`'da `lint`, `typecheck` ve `test` komutları olmalı; `build: true` ise `build`, `database: postgres` ise `test:integration` de. Eksik komut CI'ı düşürür.
   Python'da: `uv.lock` zorunlu; `ruff`, `pyright` ve `pytest` `dev` grubunda durur. `database: postgres` ise veritabanı isteyen testler `integration` işaretini taşır.
2. `templates/ci.yml`'i (Python'da `templates/ci-python.yml`) `.github/workflows/ci.yml` olarak kopyala ve değerleri doldur. Repoya özgü kontrol aynı dosyaya ayrı iş olarak eklenir. `tasks.yml` silinir.
3. `.github/no-ci-paths.txt` yoksa her değişiklik test edilir.
4. Dal korumasında zorunlu kontrol olarak yalnız ortak `ci` sonucunu seç (GitHub'da adı `standard / ci`).

Repolar `@v1` etiketini çağırır; etiketi yalnız Tech Lead taşır. Değişiklik önce pilot repoda dal adıyla denenir. Bu reponun kendi CI'ı workflow'u `tests/fixtures/` altındaki örnek uygulamalarda çalıştırır. Yerelde: `python3 -m unittest discover -s tests`.

Henüz yok: `pr-evidence`, `agents-md-check`, değişen satır kapsamı, API sözleşme farkı, Supabase, AI review (T-009). R2 yolları `risk.yml` gelene kadar workflow'daki varsayılan listeden okunur.
