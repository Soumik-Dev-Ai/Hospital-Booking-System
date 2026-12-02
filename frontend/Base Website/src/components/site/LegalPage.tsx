"use client";

import { useEffect } from "react";
import Link from "next/link";
import { motion } from "motion/react";
import { SITE_SCENE, setScene } from "@/lib/scene";

const EASE = [0.16, 1, 0.3, 1] as const;

export type PillarIcon = "shield" | "lock" | "user" | "clock" | "medical" | "check";

export interface LegalPillar {
  icon: PillarIcon;
  badge: string;
  title: string;
  detail: string;
}

export interface LegalSection {
  id: string;
  index: string;
  heading: string;
  paragraphs: string[];
  bullets?: string[];
  callout?: { label: string; text: string };
}

interface LegalPageProps {
  eyebrow: string;
  title: string;
  subtitle: string;
  lastUpdated: string;
  crossLink: { href: string; label: string };
  pillars: LegalPillar[];
  sections: LegalSection[];
}

function IconGlyph({ icon }: { icon: PillarIcon }) {
  const props = {
    viewBox: "0 0 24 24",
    fill: "none",
    className: "h-5 w-5 text-gold-soft",
    stroke: "currentColor",
    strokeWidth: 1.6,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
  };
  switch (icon) {
    case "shield":
      return (
        <svg {...props}>
          <path d="M12 3l7 3v5c0 5-3.2 8.7-7 10-3.8-1.3-7-5-7-10V6l7-3z" />
          <path d="M9.5 12l1.8 1.8L15 10" />
        </svg>
      );
    case "lock":
      return (
        <svg {...props}>
          <rect x="5" y="11" width="14" height="9" rx="2.5" />
          <path d="M8 11V8a4 4 0 118 0v3" />
        </svg>
      );
    case "user":
      return (
        <svg {...props}>
          <circle cx="12" cy="8" r="3.5" />
          <path d="M5 19.5c1.5-3.2 4-4.5 7-4.5s5.5 1.3 7 4.5" />
        </svg>
      );
    case "clock":
      return (
        <svg {...props}>
          <circle cx="12" cy="12" r="9" />
          <path d="M12 7v5l3.5 2" />
        </svg>
      );
    case "medical":
      return (
        <svg {...props}>
          <circle cx="12" cy="12" r="9" />
          <path d="M12 8v8M8 12h8" />
        </svg>
      );
    case "check":
      return (
        <svg {...props}>
          <circle cx="12" cy="12" r="9" />
          <path d="M8.5 12.2l2.3 2.3 4.8-4.8" />
        </svg>
      );
  }
}

export function LegalPage({
  eyebrow,
  title,
  subtitle,
  lastUpdated,
  crossLink,
  pillars,
  sections,
}: LegalPageProps) {
  useEffect(() => {
    setScene(SITE_SCENE);
  }, []);

  return (
    <div className="mx-auto max-w-6xl px-5 pb-16 pt-28 sm:px-8 sm:pt-32">
      {/* Top Action Bar */}
      <motion.div
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.5, ease: EASE }}
        className="flex flex-wrap items-center justify-between gap-3"
      >
        <Link
          href="/home"
          className="glass inline-flex min-h-[44px] items-center gap-2 rounded-full px-4 text-xs font-bold uppercase tracking-[0.2em] text-gold-soft transition hover:border-gold/40 hover:text-alabaster"
        >
          <span aria-hidden="true">←</span>
          Back to Aurelis
        </Link>
        <Link
          href={crossLink.href}
          className="glass inline-flex min-h-[44px] items-center gap-2 rounded-full px-4 text-xs font-semibold uppercase tracking-[0.18em] text-alabaster/75 transition hover:border-gold/40 hover:text-gold-soft"
        >
          {crossLink.label}
        </Link>
      </motion.div>

      {/* Editorial Hero */}
      <motion.header
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.7, ease: EASE, delay: 0.06 }}
        className="mt-10 border-b border-alabaster/10 pb-10"
      >
        <div className="flex flex-wrap items-center gap-3">
          <span className="chip text-gold-soft">{eyebrow}</span>
          <span className="chip">{lastUpdated}</span>
        </div>
        <h1 className="display-hero mt-5 text-4xl sm:text-6xl">
          <span className="text-gradient-alabaster">{title}</span>
        </h1>
        <p className="mt-5 max-w-3xl text-pretty text-[1rem] leading-relaxed text-alabaster/70 sm:text-[1.06rem]">
          {subtitle}
        </p>
      </motion.header>

      {/* Visual Trust Pillars Bento */}
      <div className="mt-10 grid gap-4 md:grid-cols-3">
        {pillars.map((p, idx) => (
          <motion.div
            key={p.title}
            initial={{ opacity: 0, y: 22 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.65, ease: EASE, delay: 0.1 + idx * 0.07 }}
            className="glass rounded-3xl p-6 transition hover:border-gold/30"
          >
            <div className="flex items-center justify-between gap-3">
              <span className="grid h-10 w-10 place-items-center rounded-2xl border border-gold/25 bg-forest-900/70">
                <IconGlyph icon={p.icon} />
              </span>
              <span className="chip text-[0.6rem]">{p.badge}</span>
            </div>
            <h2 className="mt-4 font-display text-lg text-alabaster">{p.title}</h2>
            <p className="mt-1.5 text-pretty text-[0.83rem] leading-relaxed text-alabaster/60">
              {p.detail}
            </p>
          </motion.div>
        ))}
      </div>

      {/* 2-Column TOC + Structured Clauses */}
      <div className="mt-12 grid gap-8 lg:grid-cols-[260px_1fr] lg:items-start">
        <aside className="hidden space-y-4 lg:sticky lg:top-28 lg:block">
          <nav aria-label="Document sections" className="glass-deep rounded-3xl p-5">
            <p className="eyebrow mb-4">On This Page</p>
            <ul className="space-y-1.5">
              {sections.map((s) => (
                <li key={s.id}>
                  <a
                    href={`#${s.id}`}
                    className="group flex min-h-[44px] items-center gap-3 rounded-xl px-3 py-2 text-[0.8rem] text-alabaster/65 transition hover:bg-alabaster/5 hover:text-gold-soft"
                  >
                    <span className="font-mono text-[0.68rem] font-bold text-gold/75 group-hover:text-gold">
                      {s.index}
                    </span>
                    <span className="leading-snug">{s.heading}</span>
                  </a>
                </li>
              ))}
            </ul>
          </nav>

          <div className="glass rounded-3xl p-5">
            <p className="eyebrow">Concierge Compliance</p>
            <p className="mt-2 text-[0.8rem] leading-relaxed text-alabaster/65">
              Questions regarding privacy, records, or account authorization:
            </p>
            <a
              href="mailto:hospitalbookingsystem.0512@gmail.com"
              className="mt-3 inline-flex min-h-[44px] items-center text-xs font-semibold text-gold-soft underline decoration-gold/30 underline-offset-4 transition hover:text-alabaster"
            >
              hospitalbookingsystem.0512@gmail.com
            </a>
          </div>
        </aside>

        <div className="space-y-6">
          {sections.map((s, idx) => (
            <motion.section
              id={s.id}
              key={s.id}
              initial={{ opacity: 0, y: 26 }}
              whileInView={{ opacity: 1, y: 0 }}
              viewport={{ once: true, margin: "-40px" }}
              transition={{ duration: 0.7, ease: EASE, delay: (idx % 2) * 0.06 }}
              className="glass group relative scroll-mt-28 overflow-hidden rounded-[26px] p-6 transition-colors duration-500 hover:border-gold/30 sm:p-8"
            >
              <span
                aria-hidden="true"
                className="pointer-events-none absolute -right-2 top-3 font-display text-7xl font-semibold text-alabaster/[0.04] transition-colors duration-500 group-hover:text-gold/10"
              >
                {s.index}
              </span>

              <div className="relative">
                <div className="flex items-center gap-3">
                  <span className="font-mono text-xs font-bold tracking-widest text-gold/80">
                    {s.index}
                  </span>
                  <span className="h-px w-8 bg-gold/30" />
                </div>
                <h2 className="mt-2 font-display text-2xl font-normal text-alabaster sm:text-[1.65rem]">
                  {s.heading}
                </h2>

                <div className="mt-4 space-y-3 text-pretty text-[0.92rem] leading-7 text-alabaster/75">
                  {s.paragraphs.map((p, pIdx) => (
                    <p key={pIdx}>{p}</p>
                  ))}
                </div>

                {s.bullets && s.bullets.length > 0 && (
                  <ul className="mt-4 grid gap-2.5 sm:grid-cols-2">
                    {s.bullets.map((b) => (
                      <li
                        key={b}
                        className="flex items-start gap-2.5 rounded-2xl border border-alabaster/8 bg-forest-950/35 px-4 py-3 text-[0.83rem] leading-relaxed text-alabaster/75"
                      >
                        <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-gold" />
                        <span>{b}</span>
                      </li>
                    ))}
                  </ul>
                )}

                {s.callout && (
                  <div className="mt-5 rounded-2xl border border-gold/25 bg-gold/[0.06] px-4 py-3.5">
                    <p className="text-[0.65rem] font-bold uppercase tracking-[0.22em] text-gold">
                      {s.callout.label}
                    </p>
                    <p className="mt-1 text-[0.84rem] leading-relaxed text-alabaster/80">
                      {s.callout.text}
                    </p>
                  </div>
                )}
              </div>
            </motion.section>
          ))}
        </div>
      </div>

      {/* Bottom CTA Strip */}
      <motion.div
        initial={{ opacity: 0, y: 20 }}
        whileInView={{ opacity: 1, y: 0 }}
        viewport={{ once: true }}
        transition={{ duration: 0.65, ease: EASE }}
        className="glass-deep mt-14 flex flex-col items-start justify-between gap-5 rounded-3xl p-6 sm:flex-row sm:items-center sm:p-8"
      >
        <div>
          <p className="eyebrow">Aurelis Governance</p>
          <p className="mt-1.5 font-display text-xl text-alabaster">
            Review our companion legal document or return to care booking.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Link href={crossLink.href} className="btn btn-float min-h-[44px] px-5 py-2.5 text-xs">
            {crossLink.label}
          </Link>
          <Link href="/home" className="btn btn-gold min-h-[44px] px-6 py-2.5 text-xs">
            Practice Overview
          </Link>
        </div>
      </motion.div>
    </div>
  );
}
