// The languages Whisper knows, for the "Spoken language" list. The groups follow how many mistakes
// Whisper is known to make in each.
const LANGUAGES = {
  "": { auto: "Detect", id: "Indonesian", en: "English", ja: "Japanese" },
  "Good accuracy": {
    af: "Afrikaans", ar: "Arabic", hy: "Armenian", az: "Azerbaijani", be: "Belarusian", bs: "Bosnian",
    bg: "Bulgarian", yue: "Cantonese", ca: "Catalan", "zh-Hans": "Chinese (Simplified)",
    "zh-Hant": "Chinese (Traditional)", hr: "Croatian", cs: "Czech", da: "Danish", nl: "Dutch",
    et: "Estonian", tl: "Filipino (Tagalog)", fi: "Finnish", fr: "French", gl: "Galician", de: "German",
    el: "Greek", he: "Hebrew", hi: "Hindi", hu: "Hungarian", is: "Icelandic", it: "Italian", kn: "Kannada",
    kk: "Kazakh", ko: "Korean", lv: "Latvian", lt: "Lithuanian", mk: "Macedonian", ms: "Malay",
    mi: "Maori", mr: "Marathi", ne: "Nepali", no: "Norwegian", fa: "Persian", pl: "Polish",
    pt: "Portuguese", ro: "Romanian", ru: "Russian", sr: "Serbian", sk: "Slovak", sl: "Slovenian",
    es: "Spanish", sw: "Swahili", sv: "Swedish", ta: "Tamil", th: "Thai", tr: "Turkish", uk: "Ukrainian",
    ur: "Urdu", vi: "Vietnamese", cy: "Welsh",
  },
  "More mistakes, check the words": {
    sq: "Albanian", am: "Amharic", as: "Assamese", ba: "Bashkir", eu: "Basque", bn: "Bengali", br: "Breton",
    my: "Burmese", fo: "Faroese", ka: "Georgian", gu: "Gujarati", ht: "Haitian Creole", ha: "Hausa",
    haw: "Hawaiian", jw: "Javanese", km: "Khmer", lo: "Lao", la: "Latin", ln: "Lingala",
    lb: "Luxembourgish", mg: "Malagasy", ml: "Malayalam", mt: "Maltese", mn: "Mongolian",
    nn: "Norwegian Nynorsk", oc: "Occitan", ps: "Pashto", pa: "Punjabi", sa: "Sanskrit", sn: "Shona",
    sd: "Sindhi", si: "Sinhala", so: "Somali", su: "Sundanese", tg: "Tajik", tt: "Tatar", te: "Telugu",
    bo: "Tibetan", tk: "Turkmen", uz: "Uzbek", yi: "Yiddish", yo: "Yoruba",
  },
};

if (typeof module !== "undefined") module.exports = { LANGUAGES };
