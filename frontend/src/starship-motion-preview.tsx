import { useId, useState } from "react";
import { Button, Chips, Row, t } from "@forge/kit";
import type { HardpointDoc } from "./starship-types";

type Mode = "idle" | "cruise" | "boost";
const MODES: Mode[] = ["idle", "cruise", "boost"];
const EXTENT = { idle: 0.6, cruise: 1.35, boost: 2.4 };

/** Reuse the source hull. Effects follow the working hardpoint document; nothing is saved or generated. */
export function StarshipMotionPreview({ doc, image }: { doc: HardpointDoc; image: string }) {
  const [open, setOpen] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [mode, setMode] = useState<Mode>("idle");
  const id = useId().replace(/[^a-zA-Z0-9_-]/g, "_");
  const engines = doc.points.filter((point) => point.kind === "engine");
  const lights = doc.points.filter((point) => point.kind === "light");
  const margin = Math.min(doc.width, doc.height) * 0.10;
  const settings = t("starship.motion.settings");

  function toggle(next: boolean) { setOpen(next); if (!next) setPlaying(false); }

  return <section className="sf-motion" data-sf-motion data-mode={mode} data-playing={playing}>
    <Row wrap justify="between">
      <strong>{t("starship.motion.title")}</strong>
      <Button size="sm" data-sf-motion-open aria-controls={id} aria-expanded={open} onClick={() => toggle(!open)}>
        {t(open ? "starship.motion.close" : "starship.motion.open")}
      </Button>
    </Row>
    {open && <div className="sf-motion-body" id={id} data-sf-motion-body>
      <p className="fk-hint">{t("starship.motion.hint")}</p>
      <Row wrap>
        <Chips label={settings} value={mode} choices={MODES.map(value => ({ value, label: t(`starship.motion.${value}`) }))} onChange={setMode} />
        <Button size="sm" data-sf-motion-play aria-pressed={playing} onClick={() => setPlaying(on => !on)}>
          {t(playing ? "starship.motion.pause" : "starship.motion.play")}
        </Button>
      </Row>
      <svg className="sf-motion-stage" data-sf-motion-stage width={doc.width + margin * 2} height={doc.height + margin * 2}
        viewBox={`${-margin} ${-margin} ${doc.width + 2 * margin} ${doc.height + 2 * margin}`} role="img" aria-label={t("starship.motion.title")}>
        <defs>
          <linearGradient id={`${id}-trail`} x2="100%" y2="0%"><stop stopColor="#dbffff" /><stop offset=".4" stopColor="#57ddff" stopOpacity=".75" /><stop offset="1" stopColor="#2a71ff" stopOpacity="0" /></linearGradient>
        </defs>
        <image href={image} width={doc.width} height={doc.height} data-sf-motion-hull />
        {engines.map(point => {
          const radius = Math.max(margin * .04, Math.min(margin * .20, point.size * .34));
          const length = Math.max(radius * 3, Math.min(margin * 1.6, point.size * EXTENT[mode]));
          return <g key={point.id} data-sf-motion-engine transform={`translate(${point.x} ${point.y}) rotate(${point.angle})`}>
            <g className="sf-motion-trail">
              <path d={`M 0 ${-radius} Q ${length * .60} ${-radius * .45} ${length} 0 Q ${length * .60} ${radius * .45} 0 ${radius} Z`} fill={`url(#${id}-trail)`} />
              <ellipse rx={radius * .36} ry={radius * .7} fill="#c7fdff" />
            </g>
          </g>;
        })}
        {lights.map(point => <circle key={point.id} data-sf-motion-light className="sf-motion-light" cx={point.x} cy={point.y}
          r={Math.max(margin * .025, Math.min(margin * .09, point.size * .19))} fill="#fff3a9" />)}
      </svg>
      {engines.length === 0 && <p className="fk-hint" data-sf-motion-no-engines>{t("starship.motion.noEngines")}</p>}
      <p className="fk-hint sf-motion-reduced">{t("starship.motion.reduced")}</p>
    </div>}
  </section>;
}
