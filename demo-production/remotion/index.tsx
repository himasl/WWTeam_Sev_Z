import React from 'react';
import { AbsoluteFill, Composition, Easing, Freeze, Img, interpolate, registerRoot, Sequence, staticFile, useCurrentFrame } from 'remotion';

type Rect = { x: number; y: number; width: number; height: number };
type Shot = { width: number; height: number; marks: Record<string, Rect> };
type Restriction = { date: string; depth: number; cargo: number | null; status: string };
type Evidence = {
  forecast: { date: string; depth: string; status: string }[];
  restrictions: Restriction[];
  result: { delivered: number; shortage: number; cost: number; independentlyVerified: boolean };
};
type DemoProps = { shots: Record<string, Shot>; evidence: Evidence };
type PlateProps = {
  id: string;
  shots: DemoProps['shots'];
  x: number;
  y: number;
  width: number;
  zoom?: number;
  focalX?: number;
  focalY?: number;
  focalFromTop?: number;
  source?: Rect;
  marks?: { id: string; strength: number }[];
};

const dark = '#122623';
const muted = '#4d6863';
const teal = '#007b73';
const hair = '#c9ded8';
const white = '#fff';
const wash = '#f2f8f6';
const ease = Easing.bezier(0.25, 0.1, 0.2, 1);
const blend = (f: number, from: number, to: number) =>
  interpolate(f, [from, to], [0, 1], { extrapolateLeft: 'clamp', extrapolateRight: 'clamp', easing: ease });
const format = new Intl.NumberFormat('ru-RU');

function Header({ title, note }: { title: string; note: string }) {
  return <div style={{ position: 'absolute', top: 54, left: 100, right: 100 }}>
    <div style={{ color: teal, fontSize: 24, fontWeight: 700, letterSpacing: 2 }}>ЗАВОЗУ БЫТЬ!</div>
    <div style={{ fontSize: 59, lineHeight: 1.18, fontWeight: 700, letterSpacing: -1.6, marginTop: 16 }}>{title}</div>
    <div style={{ fontSize: 27, color: muted, marginTop: 8 }}>{note}</div>
  </div>;
}

function Plate({ id, shots, x, y, width, zoom = 1, focalX = 0.5, focalY = 0.5, focalFromTop,
  source, marks = [] }: PlateProps) {
  const shot = shots[id];
  const crop = source ?? { x: 0, y: 0, width: shot.width, height: shot.height };
  const scale = width / crop.width;
  const height = crop.height * scale;
  return <div style={{
    position: 'absolute', left: x, top: y, width, height, background: white, border: '1px solid ' + hair,
    borderRadius: 19, boxShadow: '0 12px 44px #154c4220', overflow: 'hidden',
  }}>
    <div style={{ position: 'absolute', inset: 0, transform: `scale(${zoom})`,
      transformOrigin: `${focalX * 100}% ${focalFromTop ?? focalY * height}px` }}>
      <Img src={staticFile(id + '.png')} style={{
        position: 'absolute', left: -crop.x * scale, top: -crop.y * scale,
        width: shot.width * scale, height: shot.height * scale,
      }} />
      {marks.map(({id: key, strength}) => {
        const mark = shot.marks[key];
        if (!mark || strength <= 0) return null;
        return <div key={key} style={{
          position: 'absolute', left: (mark.x - crop.x) * scale, top: (mark.y - crop.y) * scale,
          width: mark.width * scale, height: mark.height * scale,
          boxSizing: 'border-box', borderRadius: 8, opacity: strength,
          boxShadow: 'inset 0 0 0 3px #00897b99, 0 0 18px #007b7330', background: '#00897b0c',
        }} />;
      })}
    </div>
  </div>;
}

function Reveal({ children, start = 0, duration = 10 }: React.PropsWithChildren<{ start?: number; duration?: number }>) {
  const p = blend(useCurrentFrame(), start, start + duration);
  return <AbsoluteFill style={{ background: white, opacity: p, transform: `translateY(${12 * (1 - p)}px)` }}>{children}</AbsoluteFill>;
}

function Operations({ shots }: DemoProps) {
  const f = useCurrentFrame();
  const p = blend(f, 12, 104);
  return <>
    <Header title="Оперативное управление перевозками" note="Нижнеянск — Северный — Усть-Куйга" />
    <Plate shots={shots} id="operations" x={284 - 70 * p} y={235 - 19 * p} width={1352 + 77 * p} />
  </>;
}

function Forecast({ shots, evidence }: DemoProps) {
  const f = useCurrentFrame();
  const after = f >= 38;
  const progress = blend(f, 43, 145);
  const mark = after
    ? [{ id: 'horizon', strength: 1 - blend(f, 53, 78) },
       { id: 'ridge', strength: 0.9 * blend(f, 65, 103) },
       { id: 'values', strength: 0.55 * blend(f, 100, 140) }]
    : [{ id: 'horizon', strength: blend(f, 8, 24) }];
  return <>
    <Header title="Прогноз глубины на 1–3 суток" note="Архив РЕЧ-22 · Усть-Куйга · срез 25.09.2026" />
    <Plate shots={shots} id={after ? 'forecast-3' : 'forecast-1'} x={100 - 13 * progress} y={246 - 13 * progress} width={1398 + 34 * progress}
      marks={mark} />
    {after && <div style={{
      position: 'absolute', left: 1535, top: 270, width: 285, height: 610, borderLeft: '2px solid ' + hair,
      paddingLeft: 32, color: dark, opacity: blend(f, 43, 63),
    }}>
      <div style={{ fontSize: 22, color: muted, fontWeight: 700 }}>RIDGE · 3 СУТОК</div>
      {evidence.forecast.map((point, index) => {
        const p = blend(f, 58 + index * 10, 78 + index * 10);
        return <div key={point.date} style={{ marginTop: 39, opacity: p, transform: `translateY(${11 * (1 - p)}px)` }}>
          <div style={{ fontSize: 24, color: muted }}>{point.date.slice(0, 5)}</div>
          <div style={{ fontSize: 41, color: teal, fontWeight: 700, marginTop: 4 }}>{point.depth}</div>
        </div>;
      })}
    </div>}
  </>;
}

function Restrictions({ shots, evidence }: DemoProps) {
  const f = useCurrentFrame();
  const [limited, closed] = evidence.restrictions.slice(-2);
  return <>
    <Header title="Глубина → осадка → допустимая загрузка" note="Демо-судно · синтетический профиль · запас под килем 10 см" />
    <Plate shots={shots} id="restrictions" x={100} y={244} width={1720} marks={[
      { id: 'limited', strength: blend(f, 16, 38) },
      { id: 'closed', strength: blend(f, 69, 92) },
    ]} />
    <div style={{ position: 'absolute', left: 100, top: 898, right: 100, display: 'flex', gap: 20 }}>
      {[limited, closed].map((row, i) => <div key={row.date} style={{
        flex: 1, padding: '21px 26px', background: wash, borderRadius: 15, fontSize: 28, fontWeight: 700,
        opacity: blend(f, 20 + i * 50, 37 + i * 50),
      }}>
        <span style={{ color: teal }}>{row.depth} см</span>
        {' глубина → '}{row.depth - 10}{' см предел осадки → '}{row.cargo === null ? 'проход закрыт' : `${row.cargo} т`}
      </div>)}
    </div>
  </>;
}

function Scenario({ shots }: DemoProps) {
  const f = useCurrentFrame();
  const open = f >= 17;
  const p = blend(f, 22, 38);
  return <>
    <Header title="MILP: оптимизация плана перевозок" note="Модельный мультимодальный сценарий" />
    {!open && <Plate id="scenario-closed" shots={shots} x={100} y={324} width={1720}
      marks={[{ id: 'summary', strength: blend(f, 2, 12) }]} />}
    {open && <div style={{ opacity: 0.45 + 0.55 * p }}>
      <Plate id="scenario" shots={shots} x={100} y={294 - 18 * p} width={1720}
        marks={[
          { id: 'corrected', strength: blend(f, 57, 78) },
          { id: 'route', strength: blend(f, 108, 130) },
        ]} />
    </div>}
    {open && <div style={{
      position: 'absolute', left: 100, right: 100, top: 819, padding: '23px 30px',
      background: wash, borderRadius: 16, color: teal, fontSize: 36, fontWeight: 700,
      opacity: blend(f, 124, 149),
    }}>Перевалка → доставка автомобилем</div>}
  </>;
}

function Metrics({ evidence, final = false }: { evidence: Evidence; final?: boolean }) {
  const f = useCurrentFrame();
  const { delivered, shortage, cost } = evidence.result;
  const items = [[final ? `${delivered}/${delivered + shortage} т` : `${delivered} из ${delivered + shortage} т`, 'Доставлено'],
    [`${shortage} т`, 'Дефицит'], [`${format.format(cost)} ₽`, final ? 'Расходы' : 'Транспортные расходы']];
  return <div style={{
    position: 'absolute', left: 100, right: 100, top: final ? 443 : 260, display: 'flex', gap: 22,
  }}>
    {items.map(([number, label], index) => {
      const p = final ? 1 : blend(f, 4 + 8 * index, 25 + 8 * index);
      return <div key={label} style={{
        boxSizing: 'border-box', flex: 1, padding: final ? '40px 30px' : '29px 35px', borderRadius: 18,
        border: '1px solid ' + hair, background: wash, textAlign: final ? 'center' : 'left',
        opacity: p, transform: `translateY(${13 * (1 - p)}px)`,
      }}>
        <div style={{ color: teal, fontSize: final ? 84 : 68, lineHeight: 1, fontWeight: 700, letterSpacing: -2 }}>{number}</div>
        <div style={{ color: muted, fontSize: final ? 31 : 26, marginTop: 15 }}>{label}</div>
      </div>;
    })}
  </div>;
}

function Results({ shots, evidence }: DemoProps) {
  const f = useCurrentFrame();
  const p = blend(f, 38, 154);
  return <>
    <Header title="Альтернативный план доставки" note="Перевалка и автомобильное плечо · модельный сценарий" />
    <Metrics evidence={evidence} />
    <Plate id="results" shots={shots} x={132 - 32 * p} y={560 - 14 * p} width={1656 + 64 * p}
      marks={[{ id: 'corrected', strength: 1 - 0.63 * p }, { id: 'route', strength: p }]} />
  </>;
}

function Ending({ shots, evidence }: DemoProps) {
  const f = useCurrentFrame();
  const p = blend(f, 16, 28);
  return <>
    <AbsoluteFill style={{ opacity: 1 - p }}>
      <Header title="План прошёл независимую проверку" note="Модельный мультимодальный сценарий" />
      <Plate id="verified" shots={shots} x={100} y={341} width={1720}
        marks={[{ id: 'verification', strength: 1 }]} />
    </AbsoluteFill>
    <AbsoluteFill style={{ opacity: p, background: white }}>
      <div style={{ position: 'absolute', left: 100, right: 100, top: 282, textAlign: 'center',
        color: teal, fontSize: 103, fontWeight: 700, letterSpacing: -2 }}>ЗАВОЗУ БЫТЬ!</div>
      <Metrics evidence={evidence} final />
      <div style={{ position: 'absolute', left: 0, right: 0, top: 745, textAlign: 'center',
        fontSize: 45, fontWeight: 700 }}>Система рассчитывает. Диспетчер решает.</div>
      <div style={{ position: 'absolute', left: 0, right: 0, top: 834, textAlign: 'center',
        color: muted, fontSize: 27 }}>Результат модельного сценария</div>
    </AbsoluteFill>
  </>;
}

function Demo(props: DemoProps) {
  const frame = useCurrentFrame();
  const scenes = [
    { start: 0, length: 120, Component: Operations },
    { start: 120, length: 180, Component: Forecast },
    { start: 300, length: 150, Component: Restrictions },
    { start: 450, length: 180, Component: Scenario },
    { start: 630, length: 180, Component: Results },
    { start: 810, length: 90, Component: Ending },
  ];
  return <AbsoluteFill style={{
    fontFamily: 'Arial, sans-serif', color: dark, background: white,
    fontVariantNumeric: 'tabular-nums',
  }}>
    {scenes.map(({ start, length, Component }, index) => {
      const previous = scenes[index - 1];
      return <Sequence key={start} from={start} durationInFrames={length} premountFor={8}>
        {previous && <Sequence durationInFrames={3}>
          <AbsoluteFill style={{ opacity: 1 - blend(frame, start, start + 3) }}>
            <Freeze frame={previous.length - 1}><previous.Component {...props} /></Freeze>
          </AbsoluteFill>
        </Sequence>}
        {previous ? <Reveal start={2} duration={6}><Component {...props} /></Reveal> : <Component {...props} />}
      </Sequence>;
    })}
  </AbsoluteFill>;
}

registerRoot(() => <Composition id="ZavozuByt" component={Demo} width={1920} height={1080} fps={30}
  durationInFrames={900} defaultProps={{ shots: {}, evidence: { forecast: [], restrictions: [],
    result: { delivered: 0, shortage: 0, cost: 0, independentlyVerified: false } } }} />);
