# The-Leapers/.github

The Leapers ve xLab'ın ortak kaynak reposu (ITD-025). Buradaki kurallar iki org'a (The-Leapers, xLab-London) aynı biçimde uygulanır.

| Yol | Ne | Karar |
|---|---|---|
| `agents/core.md` | Bütün repoların `AGENTS.md`'sine kopyalanan ortak agent çekirdeği | ITD-032 |
| `templates/AGENTS.md`, `templates/CLAUDE.md` | Yeni ve mevcut repolar için şablon | ITD-032 |

Kurallar ve gerekçeleri: The-Leapers/engineering-playbook (Bölüm 9, ITD-006, ITD-032). Bu repoya her değişiklik PR ile gelir; `agents/` R2'dir, Tech Lead approval'ı ister.

## Çekirdeği bir repoya koymak

1. `templates/AGENTS.md`'yi reponun köküne kopyala; mevcut AGENTS.md varsa yalnız işaretli bloğu başlık satırının hemen altına ekle.
2. `agents/core.md`'de `<!-- core:start -->` ile `<!-- core:end -->` arasındaki metni `ortak-cekirdek:basla` ve `ortak-cekirdek:bitir` işaretlerinin arasına koy.
3. `CLAUDE.md` yalnız `@AGENTS.md` satırını içerir. `.cursorrules` silinir; `.cursor/rules/*.mdc` yalnız klasöre özel kural tutar ve AGENTS.md'ye atıf verir.

Senkronizasyon workflow'u ve `agents-md-check` henüz yok (ITD-032, Yapılacaklar 4); o zamana kadar blok elle kopyalanır.

