"use client";

import dynamic from "next/dynamic";
import { useEffect, useState } from "react";

const Canvas = dynamic(() => import("@/components/three/LiquidGlassCanvas").then(m => m.LiquidGlassCanvas), { ssr: false });

export default function DeferredScene() {
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const refresh = () => setEnabled(!motion.matches);
    const timer = window.setTimeout(refresh, 800);
    motion.addEventListener("change", refresh);
    return () => {
      window.clearTimeout(timer);
      motion.removeEventListener("change", refresh);
    };
  }, []);
  return enabled ? <Canvas className="h-full w-full" /> : null;
}
