/** Types, texts and helpers for the VIP / VVIP / Season application and payment pages. */

export type Tier = { min: number; percent: number };

export type Plan = {
  id: number;
  name: string;
  description: string;
  unit: string;
  unit_label: string;
  unit_label_plural: string;
  price_per_unit: number;
  currency: string;
  min_units: number;
  max_units: number;
  length_discounts: Tier[];
  car_discounts: Tier[];
  online?: boolean;
};

export type Quote = {
  unit: string;
  units: number;
  cars: number;
  currency: string;
  price_per_unit: number;
  subtotal: number;
  length_percent: number;
  length_discount: number;
  car_percent: number;
  car_discount: number;
  discount_total: number;
  total: number;
  starts_at?: string;
  ends_at?: string;
};

export type Period = {
  id: number;
  plan_name: string;
  units: number;
  unit: string;
  cars: number;
  amount: number;
  currency: string;
  starts_at: string | null;
  ends_at: string | null;
};

export type Intent = { id: number; status: string; amount: number; currency: string; phone?: string; message?: string };

export type AccountPage = {
  account: {
    name: string;
    kind: string;
    cars: string[];
    active: Period | null;
    upcoming: Period[];
    paid_until: string | null;
    paid_seats: number;
    approved_plan_id: number | null;
    approved_plan_name: string;
  };
  plans: Plan[];
  intent: Intent | null;
  payment_mode: string;
  server_time: string;
};

export type Lang = "en" | "sw";

export const S = {
  en: {
    applyTitle: "Apply for VIP, VVIP or Season parking",
    heroTag: "Monthly parking",
    heroTitle: "Park every day. Skip the exit queue.",
    benefits: ["Your cars open the gate by themselves", "Pay monthly with mobile money", "For you, your family or your company"],
    stepPlan: "Choose a plan",
    stepYou: "About you",
    stepCars: "Your cars",
    stepWhy: "Why are you applying?",
    removeCar: "Remove",
    privacy: "We use these details only to review your application.",
    nextSteps: ["The parking office reviews your application", "You receive an SMS with your payment link", "Pay for the months and cars you choose"],
    whatNext: "What happens next",
    from: "from",
    applyIntro: "Tell us about you and your cars. The parking office reviews every application and will contact you.",
    plan: "Plan you are applying for",
    perCarPer: "per car per",
    name: "Full name",
    phone: "Mobile number",
    email: "Email (optional)",
    applyingAs: "Applying as",
    personal: "Personal",
    company: "Company",
    companyName: "Company name",
    business: "Do you own or run a business inside the mall?",
    yes: "Yes",
    no: "No",
    businessNote: "You may apply either way; the mall decides.",
    businessName: "Business name",
    businessLocation: "Shop / unit / floor (optional)",
    plates: "Number plates of your cars",
    addCar: "Add another car",
    reason: "Why are you applying?",
    reasonHint: "For example: I work here daily, I visit clients here, my company has staff here.",
    submit: "Send application",
    sending: "Sending...",
    sentTitle: "Application sent",
    sentText: "Keep this link to check your application and, once approved, to pay:",
    reference: "Reference",
    statusTitle: "Your application",
    status: { SUBMITTED: "Waiting for review", APPROVED: "Approved", DECLINED: "Not approved" } as Record<string, string>,
    payNow: "Choose your plan and pay",
    officeNote: "Note from the parking office",
    // account page
    myParking: "My parking subscription",
    cars: "Cars",
    paidUntil: "Paid until",
    notPaid: "Not paid yet",
    insideAtOnce: "cars may be inside at the same time",
    upcoming: "Starts after the current period",
    choosePlan: "Choose a plan",
    approvedFor: "Approved for",
    otherPlanNote: "You may choose another plan; the parking office will be told.",
    howLong: "How long",
    howManyCars: "How many of your cars may be inside at the same time",
    allCars: "All your cars can be inside together",
    oneCar: "One car at a time",
    price: "Price",
    discount: "discount",
    total: "Total to pay",
    covers: "Covers",
    payWith: "Pay with mobile money",
    pay: "Pay",
    waiting: "Check your phone and enter your PIN to approve the payment.",
    paid: "Payment received. Thank you!",
    failed: "The payment did not go through. You can try again.",
    phoneInvalid: "Enter a Tanzanian mobile number, e.g. 0712 345 678",
    offline: "Cannot reach the parking server. Please try again.",
    tooMany: "Too many attempts. Try again in {s} s.",
    testMode: "Test payments only: no real money is taken.",
    noPlans: "No plans are offered online right now. Please contact the parking office.",
    notSure: "Not sure yet",
    notSureNote: "The parking office will suggest the right plan.",
    deskOnly: "Paid at the parking office",
    notFoundTitle: "Link not valid",
    notFoundText: "This link is not valid any more. Ask the parking office for a new one.",
  },
  sw: {
    applyTitle: "Omba maegesho ya VIP, VVIP au Msimu",
    heroTag: "Maegesho ya mwezi",
    heroTitle: "Egesha kila siku. Bila foleni ya kutoka.",
    benefits: ["Magari yako hufungua geti yenyewe", "Lipa kila mwezi kwa simu", "Kwa ajili yako, familia au kampuni yako"],
    stepPlan: "Chagua mpango",
    stepYou: "Kuhusu wewe",
    stepCars: "Magari yako",
    stepWhy: "Kwa nini unaomba?",
    removeCar: "Ondoa",
    privacy: "Tunatumia taarifa hizi kupitia ombi lako tu.",
    nextSteps: ["Ofisi ya maegesho inapitia ombi lako", "Unapokea SMS yenye kiungo cha malipo", "Lipia miezi na magari unayochagua"],
    whatNext: "Kinachofuata",
    from: "kuanzia",
    applyIntro: "Tueleze kuhusu wewe na magari yako. Ofisi ya maegesho hupitia kila ombi na itawasiliana nawe.",
    plan: "Mpango unaouomba",
    notSure: "Bado sina uhakika",
    notSureNote: "Ofisi ya maegesho itakushauri mpango unaofaa.",
    deskOnly: "Hulipiwa ofisi ya maegesho",
    perCarPer: "kwa gari kwa",
    name: "Jina kamili",
    phone: "Namba ya simu",
    email: "Barua pepe (si lazima)",
    applyingAs: "Unaomba kama",
    personal: "Binafsi",
    company: "Kampuni",
    companyName: "Jina la kampuni",
    business: "Je, unamiliki au unaendesha biashara ndani ya jengo?",
    yes: "Ndiyo",
    no: "Hapana",
    businessNote: "Unaweza kuomba kwa vyovyote; uamuzi ni wa uongozi.",
    businessName: "Jina la biashara",
    businessLocation: "Duka / chumba / ghorofa (si lazima)",
    plates: "Namba za magari yako",
    addCar: "Ongeza gari jingine",
    reason: "Kwa nini unaomba?",
    reasonHint: "Mfano: nafanya kazi hapa kila siku, natembelea wateja hapa, kampuni yangu ina wafanyakazi hapa.",
    submit: "Tuma ombi",
    sending: "Inatuma...",
    sentTitle: "Ombi limetumwa",
    sentText: "Hifadhi kiungo hiki ili kufuatilia ombi lako na, likikubaliwa, kulipia:",
    reference: "Namba ya ombi",
    statusTitle: "Ombi lako",
    status: { SUBMITTED: "Linasubiri kupitiwa", APPROVED: "Limekubaliwa", DECLINED: "Halikukubaliwa" } as Record<string, string>,
    payNow: "Chagua mpango na ulipie",
    officeNote: "Ujumbe kutoka ofisi ya maegesho",
    myParking: "Usajili wangu wa maegesho",
    cars: "Magari",
    paidUntil: "Imelipiwa hadi",
    notPaid: "Bado haijalipiwa",
    insideAtOnce: "magari yanaweza kuwa ndani kwa wakati mmoja",
    upcoming: "Inaanza baada ya kipindi cha sasa",
    choosePlan: "Chagua mpango",
    approvedFor: "Umekubaliwa kwa",
    otherPlanNote: "Unaweza kuchagua mpango mwingine; ofisi ya maegesho itajulishwa.",
    howLong: "Muda",
    howManyCars: "Magari mangapi yanaweza kuwa ndani kwa wakati mmoja",
    allCars: "Magari yako yote yanaweza kuwa ndani pamoja",
    oneCar: "Gari moja kwa wakati",
    price: "Bei",
    discount: "punguzo",
    total: "Jumla ya kulipa",
    covers: "Inahusu",
    payWith: "Lipa kwa pesa ya simu",
    pay: "Lipa",
    waiting: "Angalia simu yako na uweke PIN kukubali malipo.",
    paid: "Malipo yamepokelewa. Asante!",
    failed: "Malipo hayakufanikiwa. Unaweza kujaribu tena.",
    phoneInvalid: "Weka namba ya simu ya Tanzania, mfano 0712 345 678",
    offline: "Seva ya maegesho haipatikani. Tafadhali jaribu tena.",
    tooMany: "Majaribio mengi mno. Jaribu tena baada ya sekunde {s}.",
    testMode: "Malipo ya majaribio tu: hakuna pesa halisi inayokatwa.",
    noPlans: "Hakuna mpango unaotolewa mtandaoni kwa sasa. Tafadhali wasiliana na ofisi ya maegesho.",
    notFoundTitle: "Kiungo si sahihi",
    notFoundText: "Kiungo hiki hakitumiki tena. Omba kipya kutoka ofisi ya maegesho.",
  },
};

export type SubStrings = typeof S.en;

export function initialLang(): Lang {
  if (typeof window === "undefined") return "en";
  const saved = window.localStorage.getItem("zirp-lang");
  if (saved === "en" || saved === "sw") return saved;
  return navigator.language?.toLowerCase().startsWith("sw") ? "sw" : "en";
}

const UNIT_WORDS: Record<Lang, Record<string, [string, string]>> = {
  en: { DAY: ["day", "days"], WEEK: ["week", "weeks"], MONTH: ["month", "months"], YEAR: ["year", "years"] },
  sw: { DAY: ["siku", "siku"], WEEK: ["wiki", "wiki"], MONTH: ["mwezi", "miezi"], YEAR: ["mwaka", "miaka"] },
};

/** "month" / "months" (or the Swahili word) for a plan's billing unit. */
export function unitWord(plan: Pick<Plan, "unit" | "unit_label" | "unit_label_plural">, n: number, lang: Lang = "en"): string {
  const words = UNIT_WORDS[lang][plan.unit];
  if (words) return n === 1 ? words[0] : words[1];
  return n === 1 ? plan.unit_label : plan.unit_label_plural;
}

export function day(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? "—"
    : d.toLocaleDateString("en-GB", { timeZone: "Africa/Dar_es_Salaam", day: "numeric", month: "short", year: "numeric" });
}

export function discountText(tiers: Tier[], what: string): string {
  return tiers.map((t) => `${t.min}+ ${what}: ${t.percent}%`).join(" · ");
}

/** Colour family for a plan card: VVIP dark and gold, VIP gold, others blue. */
export function tier(name: string): "vvip" | "vip" | "std" {
  const n = name.toLowerCase();
  if (n.includes("vvip")) return "vvip";
  if (n.includes("vip")) return "vip";
  return "std";
}
