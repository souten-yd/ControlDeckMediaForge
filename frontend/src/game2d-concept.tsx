import { useState } from "react";
import { createStore, Button, Card, Chips, Field, Notice, Row, Stack, TextArea, t } from "@forge/kit";
import * as legacy from "./legacy/workspace.js";

// Keep the full-resolution intent independent of sprite_recipes.STYLE and its flat palette.
const originals = {
  relay: {
    subject: "industrial salvage walker", gait: "biped",
    prompt: [
      "A gigantic top-heavy bipedal salvage exosystem, monumental walking industrial crane, dark photoreal frontier",
      "science fiction production design. Stocky and massively broad upper body; a tiny recessed camera cluster between",
      "vast rectangular armored shoulder decks crowded with cooling vents, hydraulic swivels, folded gantries and thin",
      "antennas. Its head is almost hidden. Densely packed with intricate overlapping plates, black hydraulic",
      "machinery, layered cabling, access lids, interlocking mechanical fasteners and shock absorbers from top to toes.",
      "A small hot amber reactor deep inside an armored circular chest turbine. Sweeping bladed ivory ceramic armor",
      "panels forming a broken annular halo over the shoulders, fine gold light seams. Thick articulated mechanical",
      "arms with oversized asymmetric industrial claw hands. Broad armored waist and hips, heavily reinforced splayed",
      "legs with multiple parallel piston banks and huge flat cleated loader feet. Scarred dark graphite and faded",
      "off-white plating, minute ochre caution stripes, white painted serial numerals, grease and dust. Ultra-detailed",
      "grounded high-budget game production concept art, medium telephoto frontal three-quarter view, entire machine",
      "including feet, neutral warm grey studio cyclorama floor. Soft dramatic top lighting, deep shadows in panel",
      "lines, sharp worn edges, overwhelming sense of scale.",
    ].join(" "),
  },
  colossus: {
    subject: "two-legged walker", gait: "biped",
    prompt: [
      "Hyper-detailed cinematic sci-fi production illustration of an original colossal black heavy bipedal mech, a",
      "hulking walking battleship 24 meters tall. Dramatic low three-quarter frontal view of the entire machine",
      "standing heavily braced. Brutal, squat, top-heavy, almost as wide as tall. Gigantic overlapping asymmetrical",
      "shoulder armor blocks flanking a tiny recessed armored sensor head, one slender glowing amber rectangular lens",
      "barely visible. Massive boxy equipment pods and paired vectoring turbine clusters towering above both shoulders,",
      "angular sloping hull chest like a tank, broad waist hidden behind layered skirt plates. Two very thick heavy",
      "mechanical arms with enormous squared armored gauntlets. Superheavy widely splayed reverse jointed legs,",
      "oversized broad shin guards, enormous flat angular feet. Extremely dense mechanical detail, hundreds of angular",
      "layered armor plates over labyrinthine hydraulics, braided conduits, tiny warning labels, rectangular vent",
      "arrays, maintenance walkways. Desaturated graphite, charcoal and weathered ash-gray chipped steel, minute worn",
      "ochre safety stripes. Severe Japanese industrial mecha aesthetics, painterly realism, cold mist, wet concrete,",
      "diffuse overcast backlight, beautiful hard rim highlights against a pale hazy background. Full body including",
      "both feet. Premium dark science fiction vehicle concept art with a terrifying sense of scale.",
    ].join(" "),
  },
  carrier: {
    subject: "four-legged cargo carrier", gait: "quad",
    prompt: [
      "A gigantic quadrupedal industrial cargo walker on four massive jointed mechanical legs, an offworld construction",
      "machine, full body on a neutral warm grey studio floor. Four heavy hydraulic legs braced at the corners with",
      "wide segmented steel foot pads. Low rectangular central platform piled with stacks of secured dark freight",
      "containers. Yellow safety rails, a small service gantry, an articulated orange maintenance crane folded on the",
      "right side, cooling grilles, tiny access hatches, bolts and coiled hoses. Exposed blackened steel actuators",
      "under worn off-white armor plates with chipped ochre hazard stripes. Greasy seams, rust streaks and faded serial",
      "stencils. A believable brutal workhorse of immense scale. Highly detailed realistic science fiction vehicle",
      "design, rich weathering, crisp focus, diffuse skylight and strong contact shadows. Three-quarter view with",
      "margin around the entire machine.",
    ].join(" "),
  },
  hybrid: {
    subject: "hybrid salvage mech", gait: "biped",
    prompt: [
      "Frontier salvage machine, highly detailed photorealistic science fiction concept art on a warm neutral grey",
      "studio floor. One towering heavily built industrial bipedal mech, full body, front three-quarter view, standing",
      "wide and low, stooped shoulders. Extremely dense exposed black mechanical framework of hydraulic rams, socket",
      "bearings, piston rods, braided cables and bolted service panels. Small boxy recessed cyan camera head. A warm",
      "glowing amber spherical energy chamber is cradled between the heavy chest plates. Alien ivory ceramic ribs curl",
      "around the orb like a broken seashell, in sharp contrast to the old rectangular charcoal loader chassis. Thick",
      "off-center shoulder blocks with worn yellow safety stripes and chipped numeric stencils. Massive articulated",
      "arms and enormous flared armored shins, broad segmented load bearing feet. Blackened titanium, scratches, burnt",
      "edges, dusty warm grey paint rubbed through to bare steel, streaks of engine oil. Razor sharp realistic",
      "microdetail and convincing scale. Diffuse softbox illumination and deep dark contact shadows. Entire subject",
      "isolated, margin on all sides, clear silhouette.",
    ].join(" "),
  },
  alien: {
    subject: "alien ceramic automaton", gait: "quad",
    prompt: [
      "A single enormous ancient alien survey automaton standing on four long tapering articulated insect legs, full",
      "body in three-quarter view. A suspended black ovoid core with one tiny luminous cyan eye peers through a split",
      "canopy of sweeping ivory crescent carapace plates. Tall elegant asymmetric blade-shaped fins arch from its back.",
      "Several detached curved shell segments hover close to the flanks, with hairline cyan filaments bridging the",
      "gaps. Exquisitely complex dark carbon and burnished bronze spherical joints, exposed segmented inner mechanisms",
      "under overlapping bone-colored ceramic armor. Fine golden seams, hairline fractures, mineral stains and",
      "weathered grime on the old porcelain. Restrained cyan glints, subtle internal light. Highly detailed photoreal",
      "science fiction design study, crisp dramatic silhouette on a plain warm gray seamless studio floor, soft",
      "overhead light, grounded shadows, full tips of all legs visible, centered with margins.",
    ].join(" "),
  },
  grazer: {
    subject: "mineral grazer", gait: "hex",
    prompt: [
      "Photoreal xenobiology field guide plate. Full body of one titanic six-legged alien rock crustacean looming like",
      "a walking mountain, side three-quarter elevation, low viewpoint. Six long articulated crab limbs ending in",
      "massive pointed hooked tips splay far out from under a low overhanging carapace. Three distinct load bearing",
      "legs on each side. The eyeless head is tucked completely under the massive jagged front lip of the shell, hidden",
      "in shadow. Its entire shell is made of contiguous eroded volcanic shale growing outwards in overlapping",
      "razor-edged scales like a broken cliff, sharp long irregular stratified slabs. Ash grey mineral plates encrusted",
      "with small patches of muted rusty ochre lichen. Dark sinewy pleated tissue at the bases of the angular armored",
      "legs. Dust at the ground, small scattered stones for scale. Stark imposing natural silhouette. Impeccable",
      "natural history scientific illustration in earthy desaturated colors, weathered textures, rich atmospheric",
      "detail, seamless warm taupe background and diffuse overcast light. Entire organism isolated with legs clearly",
      "separated.",
    ].join(" "),
  },
  pilot: {
    subject: "engineer", gait: "biped",
    prompt: [
      "A single adult female expedition engineer, full figure standing in right-facing profile, both boots visible with",
      "margins. Short dark bob haircut, amber goggles on forehead, burnt orange cropped flight jacket, fitted graphite",
      "work trousers, cream utility harness and sturdy boots. Strong silhouette, clean separation of arms and legs.",
      "Hand-painted Japanese science fiction game character sprite, sharp dark ink contours, precise cel shading and",
      "restrained highlights. Flat muted slate blue background.",
    ].join(" "),
  },
} as const;

const stages = ["original", "profile", "contact", "pass"] as const;
type Stage = typeof stages[number];
type Subject = keyof typeof originals;

const poses = {
  biped: {
    contact: "Near heel planted forward, far foot trailing with toe still touching the ground.",
    pass: "Near leg bearing weight under the body, far knee moving forward with its foot raised.",
  },
  quad: {
    contact: "Near front and far rear feet planted forward, opposite diagonal pair trailing.",
    pass: "Near front and far rear legs supporting the hull, opposite pair lifted mid-stride.",
  },
  hex: {
    contact: "Near front, near rear and far middle feet planted. Other three legs trailing.",
    pass: "Near middle, far front and far rear legs supporting the shell. Lift the other three feet.",
  },
};

function briefFor(kind: Subject, stage: Stage): string {
  const { prompt, subject, gait } = originals[kind];
  if (stage === "original") return prompt;
  let keep = "armor plate shapes, chassis proportions, panel seams, sensor layout, joint count and weathering";
  if (kind === "pilot") keep = "face, hairstyle, clothing and boots";
  if (kind === "grazer") keep = "anatomy, shell silhouette, mineral patterns, eyes and six limbs";
  if (kind === "alien") keep = "shell segments, core, hovering fins and four slender articulated legs";
  if (kind === "relay") keep += ", white shoulder panels, chest turbine and articulated claws";
  if (kind === "hybrid") keep += ", luminous chest sphere and ceramic ribs";
  const pose = stage === "profile" ? "Standing still with the entire silhouette readable." : poses[gait][stage];
  return [
    `Use the attached image as the design reference for one ${subject}. Preserve its ${keep}.`,
    "Strict right-facing side elevation, full body with clear margins.", pose,
    "Match the reference lighting, surface materials and colors. Keep the camera scale and ground line fixed.",
    "One pose on a plain neutral background.",
  ].join(" ");
}

// Remember the chosen subject when returning from the image generator for another pose.
const selection = createStore<{ kind: Subject; stage: Stage; extra: string }>({
  kind: "relay", stage: "original", extra: "",
});

// The image form keeps its draft across tabs. Never replace another draft silently.
export function ConceptArt() {
  const { kind, stage, extra } = selection.use(state => state);
  const editable = legacy.capabilityState("image.single_reference_edit") === "available";
  const [draft, setDraft] = useState<string | null>(null);
  function transfer(previous?: string) {
    const field = document.querySelector<HTMLTextAreaElement>("#create-intent");
    if (!field) return;
    const brief = [briefFor(kind, editable ? stage : "original"), extra.trim()].filter(Boolean).join("\n");
    if (field.value.trim() && field.value !== brief && field.value !== previous) {
      setDraft(field.value);
      return;
    }
    legacy.setPurpose("image");
    field.value = brief;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.focus();
  }
  return (
    <Card data-concept>
      <Stack>
        <Chips label={t("mech.concept")} value={kind}
          choices={(Object.keys(originals) as Subject[]).map(value => ({ value, label: t(`mech.${value}`) }))}
          onChange={(value) => { selection.set({ kind: value }); setDraft(null); }} />
        {editable && <Chips label={t("mech.stage")} value={stage}
          choices={stages.map(value => ({ value, label: t(`mech.${value}`) }))}
          onChange={(value) => { selection.set({ stage: value }); setDraft(null); }} />}
        <Field label={t("mech.extra")} htmlFor="concept-extra">
          <TextArea id="concept-extra" rows={2} value={extra} maxLength={1500}
            onChange={(event) => { selection.set({ extra: event.target.value }); setDraft(null); }} />
        </Field>
        <p className="fk-hint">{t(editable && stage !== "original" ? "mech.editHint" : "mech.artHint")}</p>
        {draft === null
          ? <Row><Button data-concept-send onClick={() => transfer()}>{t("mech.open")}</Button></Row>
          : <Notice tone="warn" actions={<Row wrap>
              <Button data-concept-replace onClick={() => transfer(draft)}>{t("mech.replace")}</Button>
              <Button onClick={() => setDraft(null)}>{t("fk.cancel")}</Button>
            </Row>}>{t("mech.draft")}</Notice>}
      </Stack>
    </Card>
  );
}
