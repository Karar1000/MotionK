# MotionK vision

**MotionK is general-purpose motion understanding infrastructure.** It turns motion into structured, measurable, reusable data that AI agents (and people) can read, compare, edit and build on. The motion can come from:

- footage;
- screen recordings;
- live websites;
- existing animation files.

Point an agent at any project that involves motion, whether a render, a website, an app or a motion-graphics piece. MotionK gives it the motion as data.

There are three ways to use it:

- **Replicate:** reproduce a reference exactly, such as a shot's object and camera motion, or a website's animations frame for frame.
- **Inspired by:** take a reference's feel (its timing, easing and rhythm) and apply it to different content.
- **Original:** create new motion, using what MotionK has measured about what works.

**Every program is a client.** These all read the same motion spec through small adapters:

- Houdini and Blender;
- Three.js;
- web code (GSAP, CSS, Framer Motion);
- motion-graphics tools;
- site builders;
- other agents.

Nothing client-specific lives in the core.

## Use cases

### 3D film and renders (Houdini, Blender, Unreal)

- **Object tracking:** put a reference clip's object motion onto our own models. Working: P0.
- **Camera solve:** recover a reference shot's camera path, lens and focal length. Handheld shake becomes a reusable profile.
- **Retargeting:** apply their motion to our product, at a different size or shape.
- **Whole reference films:** camera, objects, timing, and how the cuts line up with the music.
- **Simulation guides:** dense motion as velocity fields that drive dust, smoke or cloth.
- **People (later):** body, hands and face onto rigs.

### Real-time 3D on the web (Three.js and similar)

- **Recreate scroll-driven 3D sites:**
  - camera paths bound to scroll;
  - object motion;
  - shader effects over time (dissolves, morphs).
- **Build new scenes** driven by motion taken from film footage.
- **glTF animation output,** so any engine can play it.

### 2D web and app UI (GSAP, CSS, Framer Motion)

- **Site animations** (working: P6, P7):
  - reveals, staggers, pins, scrubs, parallax and smooth-scroll feel;
  - page transitions and loaders;
  - split text, SVG drawing and morphs, mask wipes.
- **Interactive motion:** hover effects, magnetic buttons, cursor followers. These respond to the pointer, not the clock.
- **Mobile apps:** from screen recordings to iOS and Android springs.

### Motion graphics (After Effects, Lottie, Rive)

- A video of a motion piece becomes editable layers and keyframes, or Lottie / Rive.

### Understanding and creating

- **Motion tokens:** a brand's or site's motion system: its durations, easings and stagger rhythm.
- **Style library:** compare, blend and generate styles.
- **Critique:** what is off and why, such as linear easing, mixed durations, motion that is too slow, or dropped frames.
- **Design-vs-build check:** compare an implementation with the designer's prototype, frame by frame. It is visual regression testing for motion.
- **Accessibility:** reduced-motion versions, plus checks for large parallax and flashing.
- **Training data** for our own models: pairs of video and motion program.

## What the core must provide

1. **One motion spec for every kind of motion (P13).** It covers:
   - 2D layers;
   - 3D objects;
   - cameras, including the lens;
   - deforming things (skeletons, blend shapes);
   - plain values (opacity, colour, blur, shader parameters);
   - dense motion fields.

   Units and coordinate frames are explicit. Today 3D keys and web programs use two separate formats.
2. **Drivers, not just time (P16).** Motion is a function of time, scroll, pointer, hover/click state or a music beat.
3. **Layers of meaning on the same data,** each built from the one below:
   - raw samples;
   - fitted curves (bezier, spring, noise);
   - structure (hierarchy, pivots, staggers, triggers);
   - named patterns ("fade-up reveal", "orbit", "dolly zoom").
4. **Import as well as export (P14, P15).** Reading existing animation into the same spec lets the library learn without video, and lets any two sources be compared.
5. **Shared formats first (P14):**
   - USD (Houdini, Blender and Unreal all read it);
   - glTF for web 3D;
   - Lottie for 2D.

   Then come the program-specific adapters.
6. **Retargeting and editing (P18):** size-independent units, so motion moves onto another object or layout, plus retiming and blending.
7. **One check loop for every target (P19).** Render the export where it will run and compare it with the source. P7 already does this for websites.
8. **Agent access (P20).** Agents send and receive motion specs and ask questions about them, for example:
   - "what easing do the cards use?"
   - "how does this compare to that?"
   - "make this in that style."
9. **Provenance.** Every value records whether it was measured, inferred or approximated, with its confidence, so an agent knows what it can trust.

## Already covered

| Item | Where |
|---|---|
| Object tracking | P0 |
| Camera-move test | P0 |
| Shape-difference report | P0 |
| Website recorder | P6 |
| Website analysis, code output and check loop | P7 |
| Pin tool | P8 |
| Agent tool, first version | P9 |
| Own learned models | [ROADMAP](ROADMAP.md) |
| Plugins for Houdini, Nuke, Blender, After Effects | [ROADMAP](ROADMAP.md) phase 2 |

The new items are rows P13–P22 in [`collab/PLAN.md`](../collab/PLAN.md).
