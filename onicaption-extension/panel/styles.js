// The caption styles by group: [name in host.jsx, label].
const STYLES = {
  "Entrance": [
    ["none", "None"], ["pop", "Pop"], ["bounce", "Bounce"], ["jelly", "Jelly"], ["slam", "Slam"],
    ["zoomout", "Zoom Out"], ["slowzoom", "Slow Zoom"], ["stretch", "Stretch"], ["flip", "Flip"],
    ["flipup", "Flip Up"], ["rise", "Rise Up"], ["drop", "Drop"], ["ball", "Ball Drop"],
    ["slide", "Slide"], ["slideright", "Slide Right"], ["whip", "Whip"], ["spin", "Spin"],
    ["roll", "Roll In"], ["swing", "Swing"], ["blur", "Blur"], ["pixel", "Pixel"], ["tracking", "Tracking"],
    ["zoomin", "Zoom In"], ["elastic", "Elastic"], ["squash", "Squash"], ["launch", "Launch"], ["diagonal", "Diagonal"],
    ["arc", "Arc"], ["spiral", "Spiral"], ["tilt", "Tilt"], ["hinge", "Hinge"], ["twirl", "Twirl"], ["skid", "Skid"],
    ["spring", "Spring"], ["doublepop", "Double Pop"], ["squeeze", "Squeeze"], ["dissolve", "Dissolve"],
    ["focus", "Focus"], ["stamp", "Stamp"], ["lean", "Lean In"],
  ],
  "In & Out": [
    ["popout", "Pop In & Out"], ["slidethrough", "Slide Through"], ["risethrough", "Rise Through"],
    ["dropthrough", "Drop Through"], ["zoomthrough", "Zoom Through"], ["spinthrough", "Spin Through"],
    ["blurthrough", "Blur Through"], ["flipthrough", "Flip Through"], ["squeezeout", "Squeeze Out"],
  ],
  "Words": [
    ["build", "Word by Word"], ["highlight", "Highlight"], ["karaoke", "Karaoke"],
    ["spotlight", "Spotlight"], ["wordrise", "Word Rise"],
    ["worddrop", "Word Drop"], ["wordslide", "Word Slide"], ["wordpop", "Word Pop"], ["wordfade", "Word Fade"],
    ["wordblur", "Word Blur"], ["wordzoom", "Word Zoom"], ["wordjump", "Word Jump"], ["wordfocus", "Word Focus"],
  ],
  "Letters": [
    ["typing", "Typing"], ["cursor", "Cursor"], ["scramble", "Scramble"], ["letterfade", "Letter Fade"],
    ["letterpop", "Letter Pop"], ["letterrise", "Letter Rise"], ["letterdrop", "Letter Drop"],
    ["letterspin", "Letter Spin"], ["letterblur", "Letter Blur"], ["scatter", "Scatter"],
    ["letterslide", "Letter Slide"], ["letterzoom", "Letter Zoom"], ["letterbounce", "Letter Bounce"],
    ["letterflip", "Letter Flip"], ["letterstretch", "Letter Stretch"], ["lettertilt", "Letter Tilt"],
    ["letterskew", "Letter Skew"], ["zipper", "Zipper"], ["sparkle", "Sparkle"],
  ],
  "Moving": [
    ["increase", "Increase"], ["decrease", "Decrease"], ["wiggle", "Wiggle"], ["shaky", "Shaky"], ["wave", "Wave"], ["hop", "Hop"],
    ["floating", "Float"], ["sway", "Sway"], ["pulse", "Pulse"],
    ["breathe", "Breathe"], ["jello", "Jello"], ["orbit", "Orbit"], ["pendulum", "Pendulum"], ["ripple", "Ripple"], ["dance", "Dance"],
  ],
  "Color": [
    ["glow", "Glow"], ["neon", "Neon"], ["flicker", "Flicker"], ["shimmer", "Shimmer"],
    ["rainbow", "Rainbow"], ["block", "3D Block"], ["glitch", "Glitch"],
    ["fillup", "Fill Up"], ["strobe", "Strobe"], ["longshadow", "Long Shadow"],
  ],
};

// These only show letters or words, so there is nothing to make stronger.
const STEADY = ["none", "build", "typing", "cursor", "scramble"];

if (typeof module !== "undefined") module.exports = { STYLES, STEADY };
