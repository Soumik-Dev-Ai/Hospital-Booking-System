import Link from "next/link";

export interface LegalSection {
  heading: string;
  paragraphs: string[];
}

interface LegalPageProps {
  title: string;
  subtitle: string;
  lastUpdated: string;
  crossLink: { href: string; label: string };
  sections: LegalSection[];
}

export function LegalPage({
  title,
  subtitle,
  lastUpdated,
  crossLink,
  sections,
}: LegalPageProps) {
  return (
    <div className="mx-auto max-w-4xl px-5 pb-12 pt-32 sm:px-8">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <Link
          href="/home"
          className="inline-flex items-center gap-2 text-xs font-bold uppercase tracking-[0.22em] text-gold-soft transition hover:text-alabaster"
        >
          <span aria-hidden="true">←</span>
          Back to Aurelis
        </Link>
        <Link
          href={crossLink.href}
          className="text-xs font-semibold uppercase tracking-[0.2em] text-alabaster/55 transition hover:text-gold-soft"
        >
          {crossLink.label}
        </Link>
      </div>

      <header className="mt-10 border-b border-alabaster/10 pb-8">
        <p className="eyebrow">Legal · {lastUpdated}</p>
        <h1 className="mt-3 font-display text-4xl font-normal tracking-tight text-alabaster sm:text-5xl">
          {title}
        </h1>
        <p className="mt-5 max-w-2xl text-[0.98rem] leading-relaxed text-alabaster/70">
          {subtitle}
        </p>
      </header>

      <div className="mt-10 space-y-6">
        {sections.map((s) => (
          <section key={s.heading} className="glass rounded-3xl p-6 sm:p-8">
            <h2 className="font-display text-2xl font-normal text-gold-soft">
              {s.heading}
            </h2>
            <div className="mt-3 space-y-3 text-[0.92rem] leading-7 text-alabaster/75">
              {s.paragraphs.map((p, idx) => (
                <p key={idx}>{p}</p>
              ))}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
}
