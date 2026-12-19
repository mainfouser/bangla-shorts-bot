/**
 * ============================================================
 * BANGLA SHORTS AUTOMATION
 * Google Apps Script - FULL UPDATED VERSION
 * - Fetches ALL Blogger posts via pagination (1 item per run)
 * - Multi-angle unique videos when distinct angles exist + 30-day cooldown
 * - Duplicate check on /make + warning & topic suggestions + stop
 * - Homepage fallback without links when no matching post exists
 * ============================================================
 */

const CONFIG = {
  BLOGGER_URL: "https://www.homebdinfo.com",
  GEMINI_MODEL: "gemini-3.5-flash-lite",
  GEMINI_FALLBACK_MODELS: ["gemini-3.8-flash", "gemini-3.1-flash-lite"],
  GITHUB_REPO: "mainfouser/bangla-shorts-bot",
  GITHUB_WORKFLOW_FILE: "generate_shorts.yml",
  GITHUB_PUBLISH_WORKFLOW_FILE: "publish_shorts.yml",
  GITHUB_BRANCH: "main",
  SHEET_NAME: "Shorts_Queue",
  BLOGGER_PAGE_SIZE: 50,
  COOLDOWN_DAYS: 30,
  TELEGRAM_UPDATE_CACHE_SECONDS: 21600
};

const HEADERS = [
  "Post ID",
  "Date Added",
  "Post Title",
  "Post URL",
  "Shorts Title (YT)",
  "Bangla Voiceover Script",
  "Image Search Keywords (English)",
  "Status",
  "Telegram Video File ID",
  "Telegram Message ID",
  "Drive File ID",
  "Drive File URL",
  "Video Status",
  "Approval Status",
  "YouTube Status",
  "YouTube Video ID",
  "YouTube URL",
  "YouTube Published At",
  "Facebook Status",
  "Facebook Video ID",
  "Facebook URL",
  "Facebook Published At",
  "Cleanup After",
  "Cleanup Status",
  "Last Error"
];

// ============================================================
// 3. GOOGLE SHEET SETUP
// ============================================================

function setupGoogleSheet() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  if (!ss) {
    throw new Error("Google Spreadsheet পাওয়া যায়নি।");
  }

  let sheet = ss.getSheetByName(CONFIG.SHEET_NAME);
  if (!sheet) {
    sheet = ss.insertSheet(CONFIG.SHEET_NAME);
  }

  sheet.getRange(1, 1, 1, HEADERS.length).setValues([HEADERS]);

  const headerRange = sheet.getRange(1, 1, 1, HEADERS.length);
  headerRange
    .setFontWeight("bold")
    .setBackground("#1a73e8")
    .setFontColor("#ffffff")
    .setHorizontalAlignment("center")
    .setVerticalAlignment("middle")
    .setWrap(true);

  sheet.setFrozenRows(1);
  sheet.setRowHeight(1, 40);

  const widths = [
    150, 150, 250, 250, 250,
    400, 250, 150, 220, 150,
    200, 250, 150, 150, 150,
    180, 250, 180, 150, 180,
    250, 180, 180, 150, 300
  ];

  widths.forEach((width, index) => {
    sheet.setColumnWidth(index + 1, width);
  });

  PropertiesService.getScriptProperties().setProperty("SPREADSHEET_ID", ss.getId());
  Logger.log("Shorts_Queue setup completed.");
}

// ============================================================
// 4. COMMON HELPERS
// ============================================================

function getProperty_(key) {
  const value = PropertiesService.getScriptProperties().getProperty(key);
  if (!value || !value.trim()) {
    throw new Error("Script Properties-এ " + key + " পাওয়া যায়নি।");
  }
  return value.trim();
}

function getSpreadsheet_() {
  const properties = PropertiesService.getScriptProperties();
  const savedId = properties.getProperty("SPREADSHEET_ID");
  if (savedId) {
    return SpreadsheetApp.openById(savedId);
  }
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  if (!ss) {
    throw new Error("Spreadsheet পাওয়া যায়নি। প্রথমে setupGoogleSheet() রান করুন।");
  }
  properties.setProperty("SPREADSHEET_ID", ss.getId());
  return ss;
}

function getSheet_() {
  const ss = getSpreadsheet_();
  const sheet = ss.getSheetByName(CONFIG.SHEET_NAME);
  if (!sheet) {
    throw new Error("Shorts_Queue শীট পাওয়া যায়নি।");
  }
  return sheet;
}

function getHeaderMap_(sheet) {
  const lastColumn = sheet.getLastColumn();
  if (lastColumn < HEADERS.length) {
    throw new Error("Google Sheet-এর Column সংখ্যা অসম্পূর্ণ।");
  }
  const headers = sheet.getRange(1, 1, 1, lastColumn).getValues()[0];
  const map = {};
  headers.forEach((header, index) => {
    if (header) {
      map[String(header).trim()] = index + 1;
    }
  });
  HEADERS.forEach(header => {
    if (!map[header]) {
      throw new Error("Google Sheet-এ প্রয়োজনীয় Column পাওয়া যায়নি: " + header);
    }
  });
  return map;
}

function setCell_(sheet, row, header, value) {
  const map = getHeaderMap_(sheet);
  if (!map[header]) {
    throw new Error("Column পাওয়া যায়নি: " + header);
  }
  sheet.getRange(row, map[header]).setValue(value);
}

function setCells_(sheet, row, values) {
  const map = getHeaderMap_(sheet);
  Object.keys(values).forEach(header => {
    if (!map[header]) {
      throw new Error("Column পাওয়া যায়নি: " + header);
    }
    sheet.getRange(row, map[header]).setValue(values[header]);
  });
}

function appendQueueRow_(sheet, record) {
  const row = HEADERS.map(header => {
    return Object.prototype.hasOwnProperty.call(record, header) ? record[header] : "";
  });
  sheet.appendRow(row);
  return sheet.getLastRow();
}

function daysSince_(dateValue) {
  if (!dateValue) return Infinity;
  const d = dateValue instanceof Date ? dateValue : new Date(dateValue);
  if (isNaN(d.getTime())) return Infinity;
  const diffMs = Date.now() - d.getTime();
  return diffMs / (1000 * 60 * 60 * 24);
}

// ============================================================
// 5. INITIAL STATUS
// ============================================================

function initialStatus_() {
  return {
    "Status": "SCRIPT_READY",
    "Video Status": "PENDING",
    "Approval Status": "PENDING",
    "YouTube Status": "",
    "Facebook Status": "",
    "Cleanup Status": "WAITING"
  };
}

// ============================================================
// 6. TEXT & TTS VOICEOVER SANITIZER HELPERS
// ============================================================

function escapeHtml_(value) {
  return String(value || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function cleanText_(value) {
  return String(value || "")
    .replace(/<script[\s\S]*?<\/script>/gi, " ")
    .replace(/<style[\s\S]*?<\/style>/gi, " ")
    .replace(/<[^>]*>/g, " ")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;/gi, "'")
    .replace(/\s+/g, " ")
    .trim();
}

function sanitizeVoiceoverText_(text, options) {
  const opts = options || {};
  let cleaned = String(text || "");
  cleaned = cleaned
    .replace(/\[[^\]]*\]/g, " ")
    .replace(/\([^\)]*\)/g, " ")
    .replace(/[*#_~`<>|]/g, " ");

  if (opts.stripSiteMentions) {
    cleaned = cleaned
      .replace(/https?:\/\/[^\s।,!?]+/gi, " ")
      .replace(/(?:www\.)?[a-z0-9\-]+\.(?:com|org|net|gov|bd|io|info)[^\s।,!?]*/gi, " ")
      .replace(/হোম\s*বিডি\s*ইনফো\s*(ডট\s*কম)?/gi, " ");
  } else {
    cleaned = cleaned.replace(/https?:\/\/(www\.)?homebdinfo\.com[^\s।,!?]*/gi, "হোম বিডি ইনফো ডট কম");
    cleaned = cleaned.replace(/(www\.)?homebdinfo\.com/gi, "হোম বিডি ইনফো ডট কম");
  }

  const replacements = [
    [/\bNID\b/gi, "এনআইডি"], [/\bOTP\b/gi, "ওটিপি"], [/\bSMS\b/gi, "এসএমএস"],
    [/\bPDF\b/gi, "পিডিএফ"], [/\bPIN\b/gi, "পিন"], [/\bSIM\b/gi, "সিম"],
    [/\bATM\b/gi, "এটিএম"], [/\bGPS\b/gi, "জিপিএস"], [/\bUSB\b/gi, "ইউএসবি"],
    [/\bWi-?Fi\b/gi, "ওয়াইফাই"], [/\bOnline\b/gi, "অনলাইন"], [/\bOffline\b/gi, "অফলাইন"],
    [/\bWebsite\b/gi, "ওয়েবসাইট"], [/\bWeb\b/gi, "ওয়েব"], [/\bLink\b/gi, "লিংক"],
    [/\bForm\b/gi, "ফরম"], [/\bApply\b/gi, "আবেদন"], [/\bApplication\b/gi, "আবেদন"],
    [/\bDownload\b/gi, "ডাউনলোড"], [/\bUpload\b/gi, "আপলোড"], [/\bUpdate\b/gi, "আপডেট"],
    [/\bCheck\b/gi, "চেক"], [/\bVerify\b/gi, "ভেরিফাই"], [/\bVerification\b/gi, "ভেরিফিকেশন"],
    [/\bRegistration\b/gi, "রেজিস্ট্রেশন"], [/\bRegister\b/gi, "রেজিস্টার"],
    [/\bLogin\b/gi, "লগইন"], [/\bPassword\b/gi, "পাসওয়ার্ড"], [/\bAccount\b/gi, "অ্যাকাউন্ট"],
    [/\bProfile\b/gi, "প্রোফাইল"], [/\bServer\b/gi, "সার্ভার"], [/\bSystem\b/gi, "সিস্টেম"],
    [/\bDigital\b/gi, "ডিজিটাল"], [/\bSmart\b/gi, "স্মার্ট"], [/\bCard\b/gi, "কার্ড"],
    [/\bMobile\b/gi, "মোবাইল"], [/\bPhone\b/gi, "ফোন"], [/\bApp\b/gi, "অ্যাপ"],
    [/\bApps\b/gi, "অ্যাপস"], [/\bGoogle\b/gi, "গুগল"], [/\bSearch\b/gi, "সার্চ"],
    [/\bClick\b/gi, "ক্লিক"], [/\bSubmit\b/gi, "সাবমিট"], [/\bCopy\b/gi, "কপি"],
    [/\bPrint\b/gi, "প্রিন্ট"], [/\bScan\b/gi, "স্ক্যান"], [/\bPhoto\b/gi, "ছবি"],
    [/\bDocument\b/gi, "ডকুমেন্ট"], [/\bDocuments\b/gi, "ডকুমেন্টস"],
    [/\bFee\b/gi, "ফি"], [/\bCharge\b/gi, "চার্জ"], [/\bFree\b/gi, "ফ্রি"],
    [/\bBank\b/gi, "ব্যাংক"], [/\bbKash\b/gi, "বিকাশ"], [/\bNagad\b/gi, "নগদ"],
    [/\bRocket\b/gi, "রকেট"], [/\bPassport\b/gi, "পাসপোর্ট"], [/\bVisa\b/gi, "ভিসা"],
    [/\bPolice Clearance\b/gi, "পুলিশ ক্লিয়ারেন্স"], [/\bBirth Certificate\b/gi, "জন্ম নিবন্ধন"],
    [/\bDriving License\b/gi, "ড্রাইভিং লাইসেন্স"], [/\bLicense\b/gi, "লাইসেন্স"],
    [/\bTin\b/gi, "টিন"], [/\bTax\b/gi, "ট্যাক্স"], [/\bVat\b/gi, "ভ্যাট"],
    [/\bNumber\b/gi, "নম্বর"], [/\bDate\b/gi, "তারিখ"], [/\bTime\b/gi, "সময়"],
    [/\bStep\b/gi, "ধাপ"], [/\bTips\b/gi, "টিপস"], [/\bInformation\b/gi, "তথ্য"],
    [/\bDetails\b/gi, "বিস্তারিত"], [/\bVideo\b/gi, "ভিডিও"], [/\bChannel\b/gi, "চ্যানেল"],
    [/\bSubscribe\b/gi, "সাবস্ক্রাইব"], [/\bComment\b/gi, "কমেন্ট"], [/\bShare\b/gi, "শেয়ার"]
  ];

  replacements.forEach(([pattern, banglaWord]) => {
    cleaned = cleaned.replace(pattern, banglaWord);
  });

  const letterMap = {
    A: "এ", B: "বি", C: "সি", D: "ডি", E: "ই", F: "এফ", G: "জি",
    H: "এইচ", I: "আই", J: "জে", K: "কে", L: "এল", M: "এম", N: "এন",
    O: "ও", P: "পি", Q: "কিউ", R: "আর", S: "এস", T: "টি", U: "ইউ",
    V: "ভি", W: "ডব্লিউ", X: "এক্স", Y: "ওয়াই", Z: "জেড"
  };

  cleaned = cleaned.replace(/\b[A-Z]{2,5}\b/g, (match) => {
    return match.split("").map(ch => letterMap[ch] || "").join("");
  });

  cleaned = cleaned.replace(/[A-Za-z]+/g, " ");
  cleaned = cleaned
    .replace(/\s+([।,!?])/g, "$1")
    .replace(/([।,!?])([^\s।,!?])/g, "$1 $2")
    .replace(/\s+/g, " ")
    .trim();

  return cleaned;
}

// ============================================================
// 7. INITIALIZE / VALIDATE SCRIPT
// ============================================================

function validateConfiguration() {
  getProperty_("GEMINI_API_KEY");
  getProperty_("TELEGRAM_BOT_TOKEN");
  getProperty_("TELEGRAM_CHAT_ID");
  getProperty_("GITHUB_TOKEN");
  const sheet = getSheet_();
  getHeaderMap_(sheet);
  Logger.log("Configuration validation successful.");
}

// ============================================================
// 8. BLOGGER ALL-POSTS FETCHER + MULTI-ANGLE + 30-DAY RULE
// ============================================================

function fetchAllBloggerPosts_() {
  const allPosts = [];
  let startIndex = 1;
  const pageSize = CONFIG.BLOGGER_PAGE_SIZE;

  while (true) {
    const feedUrl =
      CONFIG.BLOGGER_URL +
      "/feeds/posts/default?alt=json&start-index=" +
      startIndex +
      "&max-results=" +
      pageSize;

    const response = UrlFetchApp.fetch(feedUrl, {
      muteHttpExceptions: true,
      followRedirects: true
    });

    if (response.getResponseCode() !== 200) {
      throw new Error("Blogger Feed Error (" + response.getResponseCode() + "): " + response.getContentText().substring(0, 600));
    }

    const json = JSON.parse(response.getContentText());
    const entries = json.feed && Array.isArray(json.feed.entry) ? json.feed.entry : [];

    if (!entries.length) {
      break;
    }

    for (const entry of entries) {
      const rawId = entry.id && entry.id.$t ? entry.id.$t : "";
      const postId = rawId.includes("post-") ? rawId.split("post-").pop().trim() : rawId.trim();
      const title = entry.title && entry.title.$t ? entry.title.$t.trim() : "";

      let postUrl = "";
      if (Array.isArray(entry.link)) {
        const alternate = entry.link.find(link => link.rel === "alternate");
        if (alternate && alternate.href) postUrl = alternate.href.trim();
      }

      if (!postId || !title || !postUrl) continue;

      const rawContent =
        (entry.content && entry.content.$t) ||
        (entry.summary && entry.summary.$t) ||
        "";

      const content = cleanText_(rawContent);
      allPosts.push({
        id: postId,
        title: title,
        url: postUrl,
        content: content
      });
    }

    if (entries.length < pageSize) {
      break;
    }
    startIndex += pageSize;
  }

  return allPosts;
}

function getPendingAngleQueue_() {
  const raw = PropertiesService.getScriptProperties().getProperty("PENDING_ANGLE_QUEUE");
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch (e) {
    return [];
  }
}

function savePendingAngleQueue_(queue) {
  PropertiesService.getScriptProperties().setProperty("PENDING_ANGLE_QUEUE", JSON.stringify(queue || []));
}

function extractDistinctAnglesForPost_(post) {
  const apiKey = getProperty_("GEMINI_API_KEY");
  const prompt =
    "তুমি একজন দক্ষ বাংলা কনটেন্ট স্ট্র্যাটেজিস্ট। নিচের ব্লগ পোস্টটি পড়ে দেখো এতে সত্যিই একাধিক আলাদা বিষয়, ধাপ, শর্ত বা স্বতন্ত্র অ্যাঙ্গেল আছে কি না যা থেকে আলাদা ইউনিক শর্ট ভিডিও বানানো যায়।\n\n" +
    "কঠোর নিয়ম:\n" +
    "- পোস্টে যদি একটি মাত্র বিষয় থাকে, তবে মাত্র ১টি অ্যাঙ্গেল দেবে।\n" +
    "- পোস্টে সত্যিই যদি ২ বা ৩টি আলাদা উপ-বিষয়/অ্যাঙ্গেল থাকে এবং প্রতিটির জন্য পোস্টে যথেষ্ট তথ্য থাকে, তবে সর্বোচ্চ ২ বা ৩টি আলাদা অ্যাঙ্গেল দেবে।\n" +
    "- কোনোভাবেই একই কথা ঘুরিয়ে-ফিরিয়ে বা জোর করে একাধিক অ্যাঙ্গেল বানাবে না।\n" +
    "- কোনো নতুন বা কাল্পনিক তথ্য যোগ করবে না।\n\n" +
    "পোস্ট শিরোনাম: " + post.title + "\n" +
    "পোস্টের বিষয়বস্তু: " + post.content.substring(0, 4500) + "\n\n" +
    "শুধু Valid JSON দাও (কোনো markdown বা অতিরিক্ত লেখা নয়):\n" +
    '{\n  "angles": [\n    {\n      "angle_title": "...",\n      "focus_instruction": "..."\n    }\n  ]\n}';

  const payload = {
    contents: [{ parts: [{ text: prompt }] }],
    generationConfig: {
      responseMimeType: "application/json",
      temperature: 0.3
    }
  };

  const modelsToTry = [CONFIG.GEMINI_MODEL]
    .concat(Array.isArray(CONFIG.GEMINI_FALLBACK_MODELS) ? CONFIG.GEMINI_FALLBACK_MODELS : [])
    .filter(Boolean);

  for (let m = 0; m < modelsToTry.length; m++) {
    const modelName = modelsToTry[m];
    const apiUrl =
      "https://generativelanguage.googleapis.com/v1beta/models/" +
      encodeURIComponent(modelName) +
      ":generateContent?key=" +
      encodeURIComponent(apiKey);

    const response = UrlFetchApp.fetch(apiUrl, {
      method: "post",
      contentType: "application/json",
      payload: JSON.stringify(payload),
      muteHttpExceptions: true
    });

    if (response.getResponseCode() === 200) {
      const data = JSON.parse(response.getContentText());
      const parts =
        data.candidates &&
        data.candidates[0] &&
        data.candidates[0].content &&
        data.candidates[0].content.parts
          ? data.candidates[0].content.parts
          : [];

      let txt = "";
      parts.forEach(p => {
        if (p.text && !p.thought) txt += p.text;
      });

      txt = txt.replace(/```json/gi, "").replace(/```/g, "").trim();
      const parsed = JSON.parse(txt);
      const angles = Array.isArray(parsed.angles) ? parsed.angles.slice(0, 3) : [];
      if (angles.length > 0) {
        return angles.map((a, idx) => ({
          index: idx + 1,
          angleTitle: String(a.angle_title || post.title).trim(),
          focusInstruction: String(a.focus_instruction || "").trim()
        }));
      }
    }
  }

  return [{ index: 1, angleTitle: post.title, focusInstruction: "" }];
}

function fetchBloggerPostAndGenerateScript() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) {
    Logger.log("অন্য একটি Apps Script প্রসেস চলছে।");
    return "BUSY";
  }

  let rowNumber = null;

  try {
    const sheet = getSheet_();
    const map = getHeaderMap_(sheet);
    const lastRow = sheet.getLastRow();

    const postHistory = {};
    const existingShortsTitles = new Set();

    if (lastRow > 1) {
      const data = sheet.getRange(2, 1, lastRow - 1, HEADERS.length).getValues();
      data.forEach(row => {
        const postId = String(row[map["Post ID"] - 1] || "").trim();
        const postUrl = String(row[map["Post URL"] - 1] || "").trim();
        const shortsTitle = String(row[map["Shorts Title (YT)"] - 1] || "").trim().toLowerCase();
        const dateAdded = row[map["Date Added"] - 1];
        const ageDays = daysSince_(dateAdded);

        if (shortsTitle) existingShortsTitles.add(shortsTitle);

        const keys = [];
        if (postId) keys.push("ID:" + postId);
        if (postUrl && postUrl !== CONFIG.BLOGGER_URL) keys.push("URL:" + postUrl);

        keys.forEach(k => {
          if (!postHistory[k]) {
            postHistory[k] = { count: 0, minAgeDays: Infinity };
          }
          postHistory[k].count += 1;
          if (ageDays < postHistory[k].minAgeDays) {
            postHistory[k].minAgeDays = ageDays;
          }
        });
      });
    }

    const canCreateForPost = (post) => {
      const hId = postHistory["ID:" + post.id];
      const hUrl = postHistory["URL:" + post.url];
      const h = hId || hUrl;
      if (!h) {
        return { allowed: true, existingCount: 0 };
      }
      if (h.minAgeDays < CONFIG.COOLDOWN_DAYS) {
        return { allowed: false, existingCount: h.count };
      }
      return { allowed: true, existingCount: h.count };
    };

    const allPosts = fetchAllBloggerPosts_();
    const postMap = {};
    allPosts.forEach(p => {
      postMap[p.id] = p;
    });

    let pendingAngles = getPendingAngleQueue_();
    let chosenItem = null;

    while (pendingAngles.length > 0 && !chosenItem) {
      const candidateAngle = pendingAngles.shift();
      const parentPost = postMap[candidateAngle.postId];
      if (!parentPost) continue;

      const check = canCreateForPost(parentPost);
      if (!check.allowed) continue;

      const angleTitleKey = String(candidateAngle.angleTitle || "").trim().toLowerCase();
      if (existingShortsTitles.has(angleTitleKey)) continue;

      chosenItem = {
        post: parentPost,
        angleTitle: candidateAngle.angleTitle,
        focusInstruction: candidateAngle.focusInstruction
      };
    }
    savePendingAngleQueue_(pendingAngles);

    if (!chosenItem) {
      for (const post of allPosts) {
        const check = canCreateForPost(post);
        if (!check.allowed) continue;

        const angles = extractDistinctAnglesForPost_(post);
        const filteredAngles = angles.filter(a => {
          const tKey = String(a.angleTitle || "").trim().toLowerCase();
          return tKey && !existingShortsTitles.has(tKey);
        });

        const usableAngles = filteredAngles.length > 0 ? filteredAngles : [angles[0]];
        if (!usableAngles || !usableAngles.length) continue;

        chosenItem = {
          post: post,
          angleTitle: usableAngles[0].angleTitle,
          focusInstruction: usableAngles[0].focusInstruction
        };

        if (usableAngles.length > 1) {
          const remaining = usableAngles.slice(1).map(rem => ({
            postId: post.id,
            angleTitle: rem.angleTitle,
            focusInstruction: rem.focusInstruction
          }));
          savePendingAngleQueue_(getPendingAngleQueue_().concat(remaining));
        }
        break;
      }
    }

    if (!chosenItem) {
      Logger.log("কোনো নতুন যোগ্য Blogger পোস্ট বা ৩০ দিন অতিক্রান্ত অ্যাঙ্গেল পাওয়া যায়নি।");
      return "NO_NEW_POST";
    }

    const targetPost = chosenItem.post;
    const topicInput = chosenItem.angleTitle || targetPost.title;
    const contextInput =
      targetPost.content.substring(0, 3500) +
      (chosenItem.focusInstruction ? "\n\nএই ভিডিওর বিশেষ ফোকাস অ্যাঙ্গেল: " + chosenItem.focusInstruction : "");

    const generated = callGeminiForShorts_(topicInput, contextInput, { stripSiteMentions: false });

    const record = {
      "Post ID": targetPost.id,
      "Date Added": new Date(),
      "Post Title": targetPost.title,
      "Post URL": targetPost.url,
      "Shorts Title (YT)": generated.shorts_title,
      "Bangla Voiceover Script": generated.voiceover_script,
      "Image Search Keywords (English)": generated.keywords.join(", "),
      ...initialStatus_()
    };

    rowNumber = appendQueueRow_(sheet, record);
    Logger.log("নতুন Blogger ভিডিও আইটেম Sheet-এ যুক্ত হয়েছে। Row: " + rowNumber);

    try {
      triggerGitHubWorkflow_(CONFIG.GITHUB_WORKFLOW_FILE);
      Logger.log("GitHub Video Generation Workflow চালু হয়েছে।");
    } catch (dispatchError) {
      setCell_(sheet, rowNumber, "Last Error", String(dispatchError.message).substring(0, 1000));
      Logger.log("Workflow Dispatch Error: " + dispatchError.message);
    }

    return { rowNumber: rowNumber, title: topicInput };

  } catch (err) {
    Logger.log("Blogger Fetch Error: " + err.message);
    if (rowNumber) {
      try {
        const sheet = getSheet_();
        setCell_(sheet, rowNumber, "Last Error", String(err.message).substring(0, 1000));
      } catch (ignored) {}
    }
    throw err;
  } finally {
    lock.releaseLock();
  }
}

// ============================================================
// DUPLICATE CHECK, SUGGESTIONS & HOMEPAGE MATCH FOR /make
// ============================================================

function tokenizeForSimilarity_(text) {
  const cleaned = String(text || "")
    .toLowerCase()
    .replace(/[^\u0980-\u09FFa-z0-9\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();

  const stopWords = new Set([
    "কিভাবে", "করবেন", "নিয়ম", "নিয়ম", "তথ্য", "ভিডিও", "গাইড", "সমাধান",
    "উপায়", "উপায়", "কী", "কি", "ও", "এবং", "বা", "এর", "এ", "তে", "র",
    "থেকে", "জন্য", "করে", "করা", "হয়", "হয়", "হবে", "আছে", "নেই", "দিয়ে", "দিয়ে"
  ]);

  return cleaned
    .split(" ")
    .map(w => w.trim())
    .filter(w => w.length >= 2 && !stopWords.has(w));
}

function jaccardSimilarity_(tokensA, tokensB) {
  if (!tokensA.length || !tokensB.length) return 0;
  const setA = new Set(tokensA);
  const setB = new Set(tokensB);
  let intersection = 0;
  setA.forEach(t => {
    if (setB.has(t)) intersection++;
  });
  const union = new Set([...setA, ...setB]).size;
  return union === 0 ? 0 : intersection / union;
}

function findExistingVideoForTopic_(sheet, map, topic) {
  const lastRow = sheet.getLastRow();
  if (lastRow <= 1) return null;

  const queryLower = String(topic || "").trim().toLowerCase();
  const queryTokens = tokenizeForSimilarity_(topic);
  const data = sheet.getRange(2, 1, lastRow - 1, HEADERS.length).getValues();

  let bestMatch = null;

  for (let i = 0; i < data.length; i++) {
    const row = data[i];
    const rowNum = i + 2;
    const postTitle = String(row[map["Post Title"] - 1] || "").trim();
    const shortsTitle = String(row[map["Shorts Title (YT)"] - 1] || "").trim();
    const scriptText = String(row[map["Bangla Voiceover Script"] - 1] || "").trim();
    const status = String(row[map["Status"] - 1] || "").trim();

    if (status === "REJECTED") continue;

    const combinedTitle = (postTitle + " " + shortsTitle).toLowerCase();
    const isDirectSubstring =
      (queryLower.length >= 4 && (combinedTitle.includes(queryLower) || postTitle.toLowerCase().includes(queryLower) || shortsTitle.toLowerCase().includes(queryLower))) ||
      (postTitle.toLowerCase().length >= 5 && queryLower.includes(postTitle.toLowerCase()));

    const titleTokens = tokenizeForSimilarity_(postTitle + " " + shortsTitle);
    const scriptTokens = tokenizeForSimilarity_(scriptText.substring(0, 400));
    const simTitle = jaccardSimilarity_(queryTokens, titleTokens);
    const simScript = jaccardSimilarity_(queryTokens, scriptTokens);
    const score = isDirectSubstring ? 1.0 : Math.max(simTitle * 1.15, simScript);

    if (isDirectSubstring || simTitle >= 0.45 || score >= 0.52) {
      if (!bestMatch || score > bestMatch.score) {
        bestMatch = {
          rowNumber: rowNum,
          title: shortsTitle || postTitle,
          status: status || "QUEUED",
          score: score
        };
      }
    }
  }

  return bestMatch;
}

function generateTopicSuggestions_(topic, allPosts, existingTitles) {
  const apiKey = getProperty_("GEMINI_API_KEY");
  const sampleTitles = (allPosts || [])
    .slice(0, 40)
    .map(p => p.title)
    .filter(Boolean)
    .join(" | ");

  const alreadyDone = Array.from(existingTitles || []).slice(-30).join(" | ");

  const prompt =
    "ইউজার '" + topic + "' বিষয়ে শর্ট ভিডিও বানাতে চেয়েছিল, কিন্তু এই বিষয়ে আগে ভিডিও তৈরি করা আছে।\n" +
    "ইতোমধ্যে তৈরি করা কিছু শিরোনাম: " + alreadyDone + "\n" +
    "ব্লগের কিছু পোস্টের শিরোনাম: " + sampleTitles + "\n\n" +
    "ইউজারকে ৩ থেকে ৪টি নতুন, ইউনিক ও প্রাসঙ্গিক শর্ট ভিডিওর বিষয়ের সাজেশন দাও যা আগে তৈরি হয়নি।\n" +
    "শুধু Valid JSON দাও:\n" +
    '{\n  "suggestions": ["বিষয় ১", "বিষয় ২", "বিষয় ৩"]\n}';

  const payload = {
    contents: [{ parts: [{ text: prompt }] }],
    generationConfig: {
      responseMimeType: "application/json",
      temperature: 0.7
    }
  };

  const apiUrl =
    "https://generativelanguage.googleapis.com/v1beta/models/" +
    encodeURIComponent(CONFIG.GEMINI_MODEL) +
    ":generateContent?key=" +
    encodeURIComponent(apiKey);

  try {
    const res = UrlFetchApp.fetch(apiUrl, {
      method: "post",
      contentType: "application/json",
      payload: JSON.stringify(payload),
      muteHttpExceptions: true
    });
    if (res.getResponseCode() === 200) {
      const data = JSON.parse(res.getContentText());
      const parts =
        data.candidates &&
        data.candidates[0] &&
        data.candidates[0].content &&
        data.candidates[0].content.parts
          ? data.candidates[0].content.parts
          : [];
      let txt = "";
      parts.forEach(p => {
        if (p.text && !p.thought) txt += p.text;
      });
      txt = txt.replace(/```json/gi, "").replace(/```/g, "").trim();
      const parsed = JSON.parse(txt);
      if (Array.isArray(parsed.suggestions) && parsed.suggestions.length) {
        return parsed.suggestions.map(s => String(s).trim()).filter(Boolean).slice(0, 4);
      }
    }
  } catch (e) {
    Logger.log("Suggestion error: " + e.message);
  }

  return [
    topic + " এর প্রয়োজনীয় কাগজপত্র",
    topic + " আবেদনের ধাপসমূহ",
    topic + " সম্পর্কিত সাধারণ ভুল ও সতর্কতা"
  ];
}

function findMatchingBloggerPostForTopic_(topic, allPosts) {
  if (!Array.isArray(allPosts) || !allPosts.length) return null;

  const queryLower = String(topic || "").trim().toLowerCase();
  const queryTokens = tokenizeForSimilarity_(topic);
  if (!queryTokens.length && queryLower.length < 3) return null;

  let bestPost = null;
  let bestScore = 0;

  for (const post of allPosts) {
    const titleLower = String(post.title || "").toLowerCase();
    const contentLower = String(post.content || "").substring(0, 1500).toLowerCase();
    const titleTokens = tokenizeForSimilarity_(post.title);
    const contentTokens = tokenizeForSimilarity_(post.content.substring(0, 1200));

    const exactInTitle = queryLower.length >= 3 && titleLower.includes(queryLower);
    const exactInContent = queryLower.length >= 4 && contentLower.includes(queryLower);
    const simTitle = jaccardSimilarity_(queryTokens, titleTokens);
    const simContent = jaccardSimilarity_(queryTokens, contentTokens);

    let score = simTitle * 1.2 + simContent * 0.6;
    if (exactInTitle) score += 0.7;
    else if (exactInContent) score += 0.25;

    if (score > bestScore) {
      bestScore = score;
      bestPost = post;
    }
  }

  if (bestPost && bestScore >= 0.35) {
    return bestPost;
  }
  return null;
}

// ============================================================
// 9. TELEGRAM WEBHOOK / GET
// ============================================================

function doGet(e) {
  return ContentService.createTextOutput("Bot is running OK");
}

function doPost(e) {
  let update = null;
  try {
    if (!e || !e.postData || !e.postData.contents) return ContentService.createTextOutput("No data");
    update = JSON.parse(e.postData.contents);
    if (isDuplicateTelegramUpdate_(update)) return ContentService.createTextOutput("Duplicate update");
    if (update.message && update.message.text) handleTelegramCommand_(update.message);
    if (update.callback_query) handleApprovalCallback_(update.callback_query);
    markTelegramUpdateProcessed_(update);
  } catch (err) {
    console.error("Webhook Error: " + err.stack);
    try {
      const chatId = getProperty_("TELEGRAM_CHAT_ID");
      sendTelegramMessage_(chatId, "⚠️ <b>Script Error:</b>\n<code>" + escapeHtml_(err.message) + "</code>");
    } catch (ignored) {}
  }
  return ContentService.createTextOutput("OK");
}

// ============================================================
// 10. TELEGRAM UPDATE DUPLICATE CHECK
// ============================================================

function isDuplicateTelegramUpdate_(update) {
  if (!update || update.update_id === undefined) return false;
  return Boolean(CacheService.getScriptCache().get("telegram_update_" + update.update_id));
}

function markTelegramUpdateProcessed_(update) {
  if (!update || update.update_id === undefined) return;
  CacheService.getScriptCache().put("telegram_update_" + update.update_id, "1", CONFIG.TELEGRAM_UPDATE_CACHE_SECONDS);
}

// ============================================================
// 11. TELEGRAM COMMANDS (/make, /fetch, /publish, /status, /help & SCHEDULE REPLY)
// ============================================================

function handleTelegramCommand_(message) {
  const chatId = String(message.chat.id);
  const allowedChatId = getProperty_("TELEGRAM_CHAT_ID");
  if (chatId !== allowedChatId) {
    Logger.log("Unauthorized Telegram chat.");
    return;
  }

  const messageText = String(message.text || "").trim();
  const cache = CacheService.getScriptCache();

  const pendingScheduleRow = cache.get("pending_schedule_" + chatId);
  if (pendingScheduleRow && !messageText.startsWith("/")) {
    const ok = saveScheduleForRow_(chatId, Number(pendingScheduleRow), messageText);
    if (ok) {
      cache.remove("pending_schedule_" + chatId);
    }
    return;
  }

  if (/^\/(?:fetch|check)(?:@\w+)?$/i.test(messageText)) {
    sendTelegramMessage_(chatId, "🔍 <b>নতুন Blogger পোস্ট খোঁজা হচ্ছে...</b>");
    try {
      const res = fetchBloggerPostAndGenerateScript();
      if (res === "BUSY") {
        sendTelegramMessage_(chatId, "⏳ সিস্টেম এখন ব্যস্ত আছে, কিছুক্ষণ পর আবার চেষ্টা করুন।");
      } else if (res === "NO_NEW_POST") {
        sendTelegramMessage_(chatId, "ℹ️ আপনার ব্লগে নতুন কোনো যোগ্য পোস্ট বা ৩০ দিন অতিক্রান্ত অ্যাঙ্গেল পাওয়া যায়নি।");
      } else {
        sendTelegramMessage_(
          chatId,
          "✅ <b>নতুন ভিডিও আইটেম পাওয়া গেছে এবং তৈরি শুরু হয়েছে!</b>\n\n" +
          "📌 <b>Title:</b> " + escapeHtml_(res.title) + "\n" +
          "📊 <b>Sheet Row:</b> " + res.rowNumber
        );
      }
    } catch (err) {
      sendTelegramMessage_(chatId, "❌ ত্রুটি: " + escapeHtml_(err.message).substring(0, 600));
    }
    return;
  }

  if (/^\/publish(?:@\w+)?$/i.test(messageText)) {
    try {
      triggerGitHubWorkflow_(CONFIG.GITHUB_PUBLISH_WORKFLOW_FILE);
      sendTelegramMessage_(chatId, "🚀 <b>Publish Workflow চালু করা হয়েছে!</b>\nAPPROVED বা সময়পূর্ণ ভিডিও থাকলে ১-২ মিনিটের মধ্যে পাবলিশ হয়ে যাবে।");
    } catch (err) {
      sendTelegramMessage_(chatId, "❌ Publish Workflow চালু করতে সমস্যা: " + escapeHtml_(err.message).substring(0, 600));
    }
    return;
  }

  if (/^\/status(?:@\w+)?$/i.test(messageText)) {
    const sheet = getSheet_();
    const map = getHeaderMap_(sheet);
    const rows = sheet.getDataRange().getValues();
    let counts = { SCRIPT_READY: 0, PENDING_APPROVAL: 0, APPROVED: 0, SCHEDULED: 0, PUBLISHED: 0, ERROR: 0 };

    for (let i = 1; i < rows.length; i++) {
      const st = String(rows[i][map["Status"] - 1] || "").trim();
      if (counts[st] !== undefined) counts[st]++;
      else if (st.includes("ERROR")) counts.ERROR++;
    }

    sendTelegramMessage_(
      chatId,
      "📊 <b>Shorts Queue স্ট্যাটাস:</b>\n\n" +
      "📝 Script Ready: <b>" + counts.SCRIPT_READY + "</b>\n" +
      "👀 Pending Approval: <b>" + counts.PENDING_APPROVAL + "</b>\n" +
      "✅ Approved (Instant): <b>" + counts.APPROVED + "</b>\n" +
      "⏰ Scheduled: <b>" + counts.SCHEDULED + "</b>\n" +
      "🚀 Published: <b>" + counts.PUBLISHED + "</b>\n" +
      "⚠️ Error: <b>" + counts.ERROR + "</b>"
    );
    return;
  }

  if (/^\/(?:help|start)(?:@\w+)?$/i.test(messageText)) {
    sendTelegramMessage_(
      chatId,
      "🤖 <b>Bangla Shorts Bot কমান্ড তালিকা:</b>\n\n" +
      "• <code>/fetch</code> — ব্লগার থেকে নতুন পোস্ট/অ্যাঙ্গেল এনে ভিডিও তৈরি শুরু করবে\n" +
      "• <code>/make বিষয়</code> — যেকোনো টপিক লিখে ভিডিও বানাবে (আগে ভিডিও থাকলে সতর্কবার্তা ও সাজেশন দেবে)\n" +
      "• <code>/publish</code> — অনুমোদিত ভিডিও এখনই পাবলিশ করতে ওয়ার্কফ্লো চালাবে\n" +
      "• <code>/status</code> — গুগল শিটের বর্তমান ভিডিও স্ট্যাটাস দেখাবে\n" +
      "• <code>/schedule Row সময়</code> — নির্দিষ্ট রো শিডিউল করবে (যেমন: <code>/schedule 5 8:30 PM</code>)\n" +
      "• ভিডিওর নিচে <b>🔄 Regenerate</b> চাপলে নতুন করে ভিডিও তৈরি হবে এবং <b>❌ Reject</b> চাপলে রোটি বাতিল হিসেবে সেভ থাকবে।"
    );
    return;
  }

  const schedMatch = messageText.match(/^\/schedule(?:@\w+)?\s+(\d+)\s+(.+)$/i);
  if (schedMatch) {
    saveScheduleForRow_(chatId, Number(schedMatch[1]), schedMatch[2].trim());
    return;
  }

  if (!/^\/make(?:@\w+)?(?:\s|$)/i.test(messageText)) {
    return;
  }

  const topic = messageText.replace(/^\/make(?:@\w+)?/i, "").trim();

  if (!topic) {
    sendTelegramMessage_(
      chatId,
      "⚠️ অনুগ্রহ করে একটি Topic লিখুন।\n\n<code>/make এনআইডি কার্ড সংশোধনের নিয়ম</code>"
    );
    return;
  }

  if (topic.length > 500) {
    sendTelegramMessage_(chatId, "⚠️ Topic সর্বোচ্চ ৫০০ অক্ষরের মধ্যে লিখুন।");
    return;
  }

  sendTelegramMessage_(
    chatId,
    "⏳ <b>" + escapeHtml_(topic) + "</b> যাচাই ও Shorts Script তৈরি হচ্ছে..."
  );

  let rowNumber = null;

  try {
    const sheet = getSheet_();
    const map = getHeaderMap_(sheet);

    const existingVideo = findExistingVideoForTopic_(sheet, map, topic);
    let allPosts = [];
    try {
      allPosts = fetchAllBloggerPosts_();
    } catch (feedErr) {
      Logger.log("Feed fetch warning during /make: " + feedErr.message);
    }

    if (existingVideo) {
      const existingTitlesSet = new Set();
      if (sheet.getLastRow() > 1) {
        const rows = sheet.getRange(2, 1, sheet.getLastRow() - 1, HEADERS.length).getValues();
        rows.forEach(r => {
          const st = String(r[map["Shorts Title (YT)"] - 1] || r[map["Post Title"] - 1] || "").trim();
          if (st) existingTitlesSet.add(st);
        });
      }

      const suggestions = generateTopicSuggestions_(topic, allPosts, existingTitlesSet);
      const suggestionBullets = suggestions.map(s => "• <code>/make " + escapeHtml_(s) + "</code>").join("\n");

      sendTelegramMessage_(
        chatId,
        "⚠️ <b>এই বিষয়ে আগে ভিডিও তৈরি করা হয়েছে!</b>\n\n" +
        "📌 <b>মিলে যাওয়া ভিডিও:</b> " + escapeHtml_(existingVideo.title) + " (Row " + existingVideo.rowNumber + ")\n" +
        "📊 <b>বর্তমান স্ট্যাটাস:</b> " + escapeHtml_(existingVideo.status) + "\n\n" +
        "💡 <b>নতুন যেসব বিষয়ে ভিডিও বানাতে পারেন:</b>\n" + suggestionBullets
      );
      return;
    }

    const matchedPost = findMatchingBloggerPostForTopic_(topic, allPosts);
    let postId = "TG_" + new Date().getTime();
    let postUrl = CONFIG.BLOGGER_URL;
    let sourceContext = "Topic requested via Telegram: " + topic;
    let stripSiteMentions = false;

    if (matchedPost) {
      postId = matchedPost.id;
      postUrl = matchedPost.url;
      sourceContext = matchedPost.content.substring(0, 3500);
      stripSiteMentions = false;
    } else {
      postId = "TG_HOME_" + new Date().getTime();
      postUrl = CONFIG.BLOGGER_URL;
      sourceContext =
        "বিষয়: " + topic +
        "\nনির্দেশনা: এই বিষয়ের সাথে ওয়েবসাইটের কোনো নির্দিষ্ট পোস্ট নেই। শুধু বিষয়টির ওপর ভিত্তি করে সাধারণ তথ্যনির্ভর বাংলা স্ক্রিপ্ট তৈরি করো। কোনো ওয়েবসাইট, লিংক, পোস্ট বা ব্লগের উল্লেখ করবে না।";
      stripSiteMentions = true;
    }

    const generated = callGeminiForShorts_(topic, sourceContext, {
      stripSiteMentions: stripSiteMentions,
      noLinkOrPostMention: !matchedPost
    });

    const record = {
      "Post ID": postId,
      "Date Added": new Date(),
      "Post Title": topic,
      "Post URL": postUrl,
      "Shorts Title (YT)": generated.shorts_title,
      "Bangla Voiceover Script": generated.voiceover_script,
      "Image Search Keywords (English)": generated.keywords.join(", "),
      ...initialStatus_()
    };

    rowNumber = appendQueueRow_(sheet, record);
    Logger.log("Telegram Custom Script Sheet-এ যুক্ত হয়েছে। Row: " + rowNumber);

    let dispatchSuccess = false;
    try {
      dispatchSuccess = triggerGitHubWorkflow_(CONFIG.GITHUB_WORKFLOW_FILE);
    } catch (dispatchError) {
      setCell_(sheet, rowNumber, "Last Error", String(dispatchError.message).substring(0, 1000));
      Logger.log("GitHub Dispatch Error: " + dispatchError.message);
    }

    const modeNote = matchedPost
      ? "🔗 সংযুক্ত পোস্ট: " + escapeHtml_(matchedPost.title)
      : "🏠 সোর্স: Homepage (ভিডিওতে কোনো লিংক বা পোস্ট দেখানো হবে না)";

    if (dispatchSuccess) {
      sendTelegramMessage_(
        chatId,
        "✅ <b>Script তৈরি ও Sheet-এ সংরক্ষিত হয়েছে!</b>\n\n" +
        "📊 Row: " + rowNumber + "\n" +
        modeNote + "\n" +
        "🚀 Video Generation Workflow চালু হয়েছে।"
      );
    } else {
      sendTelegramMessage_(
        chatId,
        "⚠️ Script তৈরি হয়েছে এবং Sheet-এ সংরক্ষিত হয়েছে।\n\n" +
        "📊 Row: " + rowNumber + "\n" +
        modeNote + "\n\n" +
        "GitHub Workflow চালু হয়নি। Scheduled Workflow পরবর্তীতে Row-টি নিতে পারবে।"
      );
    }
  } catch (err) {
    Logger.log("Telegram Make Error: " + err.message);
    if (rowNumber) {
      try {
        setCell_(getSheet_(), rowNumber, "Last Error", String(err.message).substring(0, 1000));
      } catch (ignored) {}
    }
    sendTelegramMessage_(
      chatId,
      "❌ Script তৈরি করতে সমস্যা হয়েছে।\n\n" + escapeHtml_(err.message).substring(0, 800)
    );
  }
}

// ============================================================
// SMART FLEXIBLE TIME PARSER (BD TIME -> UTC)
// ============================================================

function normalizeDigitsAndBangla_(str) {
  const bnDigits = { "০":"0","১":"1","২":"2","৩":"3","৪":"4","৫":"5","৬":"6","৭":"7","৮":"8","৯":"9" };
  let s = String(str || "").replace(/[০-৯]/g, d => bnDigits[d] || d);
  s = s.replace(/আগামীকাল|কালকে|কাল/gi, "tomorrow");
  s = s.replace(/আজকে|আজ/gi, "today");
  s = s.replace(/রাত|বিকাল|বিকেল|সন্ধ্যা/gi, " pm ");
  s = s.replace(/সকাল|ভোর/gi, " am ");
  s = s.replace(/দুপুর/gi, " pm ");
  s = s.replace(/টা|মিনিট/gi, " ");
  return s.replace(/\s+/g, " ").trim();
}

function parseFlexibleBdTime_(inputStr) {
  let clean = normalizeDigitsAndBangla_(inputStr);

  const nowUtc = new Date();
  const nowBd = new Date(nowUtc.getTime() + 6 * 3600 * 1000);
  let year = nowBd.getUTCFullYear();
  let month = nowBd.getUTCMonth() + 1;
  let day = nowBd.getUTCDate();
  let hasExplicitDate = false;

  if (/\btomorrow\b/i.test(clean)) {
    const tom = new Date(Date.UTC(year, month - 1, day + 1));
    year = tom.getUTCFullYear();
    month = tom.getUTCMonth() + 1;
    day = tom.getUTCDate();
    hasExplicitDate = true;
    clean = clean.replace(/\btomorrow\b/i, "").trim();
  } else if (/\btoday\b/i.test(clean)) {
    hasExplicitDate = true;
    clean = clean.replace(/\btoday\b/i, "").trim();
  }

  let dateMatch = clean.match(/(\d{4})[\-\/\.](\d{1,2})[\-\/\.](\d{1,2})/);
  if (dateMatch) {
    year = Number(dateMatch[1]);
    month = Number(dateMatch[2]);
    day = Number(dateMatch[3]);
    hasExplicitDate = true;
    clean = clean.replace(dateMatch[0], "").trim();
  } else {
    dateMatch = clean.match(/(\d{1,2})[\-\/\.](\d{1,2})[\-\/\.](\d{2,4})/);
    if (dateMatch) {
      day = Number(dateMatch[1]);
      month = Number(dateMatch[2]);
      year = Number(dateMatch[3]);
      if (year < 100) year += 2000;
      hasExplicitDate = true;
      clean = clean.replace(dateMatch[0], "").trim();
    }
  }

  let timeMatch = clean.match(/(\d{1,2})(?:[:\.\-](\d{1,2}))?\s*(am|pm)?/i);
  if (!timeMatch) {
    return null;
  }

  let hour = Number(timeMatch[1]);
  let minute = timeMatch[2] ? Number(timeMatch[2]) : 0;
  const ampm = timeMatch[3] ? timeMatch[3].toLowerCase() : "";

  if (minute < 0 || minute > 59) return null;

  if (ampm === "pm") {
    if (hour < 1 || hour > 12) return null;
    if (hour !== 12) hour += 12;
  } else if (ampm === "am") {
    if (hour < 1 || hour > 12) return null;
    if (hour === 12) hour = 0;
  } else {
    if (hour < 0 || hour > 23) return null;
  }

  let utcMs = Date.UTC(year, month - 1, day, hour - 6, minute, 0);
  let utcDate = new Date(utcMs);

  if (isNaN(utcDate.getTime())) return null;

  if (!hasExplicitDate && utcDate.getTime() <= nowUtc.getTime()) {
    utcDate = new Date(utcDate.getTime() + 24 * 3600 * 1000);
  }

  const bdDisplayDate = new Date(utcDate.getTime() + 6 * 3600 * 1000);
  const bdFormatted = Utilities.formatDate(bdDisplayDate, "UTC", "yyyy-MM-dd hh:mm a");
  const utcFormatted = Utilities.formatDate(utcDate, "UTC", "yyyy-MM-dd HH:mm") + " UTC";

  return {
    utcFormatted: utcFormatted,
    bdFormatted: bdFormatted
  };
}

function saveScheduleForRow_(chatId, rowNumber, bdTimeStr) {
  const parsed = parseFlexibleBdTime_(bdTimeStr);
  if (!parsed) {
    sendTelegramMessage_(
      chatId,
      "⚠️ সময়টি বুঝতে পারিনি! নিচের যেকোনো একটি সহজ ফরম্যাটে আবার লিখুন:\n\n" +
      "• <code>8:30 PM</code> বা <code>20:30</code> (শুধু সময়)\n" +
      "• <code>tomorrow 10:00 AM</code> বা <code>কাল সকাল ১০টা</code>\n" +
      "• <code>2026-11-23 20:00</code> বা <code>23/11/2026 8:00 PM</code>"
    );
    return false;
  }

  const sheet = getSheet_();
  if (rowNumber < 2 || rowNumber > sheet.getLastRow()) {
    sendTelegramMessage_(chatId, "⚠️ Sheet-এ Row " + rowNumber + " পাওয়া যায়নি।");
    return true;
  }

  setCells_(sheet, rowNumber, {
    "Approval Status": "SCHEDULED",
    "Status": "SCHEDULED",
    "Cleanup After": parsed.utcFormatted
  });

  try {
    const map = getHeaderMap_(sheet);
    const msgId = sheet.getRange(rowNumber, map["Telegram Message ID"]).getValue();
    if (msgId) {
      editTelegramReplyMarkup_(chatId, Number(msgId), {
        inline_keyboard: [[{ text: "⏰ Scheduled: " + parsed.bdFormatted, callback_data: "IGNORE" }]]
      });
    }
  } catch (ignored) {}

  sendTelegramMessage_(
    chatId,
    "⏰ <b>ভিডিও শিডিউল সম্পন্ন হয়েছে!</b>\n\n" +
    "📊 <b>Row:</b> " + rowNumber + "\n" +
    "🇧🇩 <b>বাংলাদেশ সময়:</b> " + parsed.bdFormatted + "\n" +
    "🌍 <b>UTC সময় (Sheet):</b> " + parsed.utcFormatted + "\n\n" +
    "<i>নির্ধারিত সময়ে ভিডিওটি স্বয়ংক্রিয়ভাবে YouTube ও Facebook-এ পাবলিশ হবে (ইনস্ট্যান্ট পাবলিশ হবে না)।</i>"
  );
  return true;
}

// ============================================================
// 12. TELEGRAM APPROVE / SCHEDULE / REGENERATE / REJECT CALLBACK
// ============================================================

function handleApprovalCallback_(callbackQuery) {
  const callbackId = callbackQuery.id;
  const data = callbackQuery.data || "";
  const message = callbackQuery.message;

  if (!message || !message.chat) {
    try { answerCallbackQuery_(callbackId, "Message পাওয়া যায়নি।"); } catch (e) {}
    return;
  }

  const chatId = String(message.chat.id);
  const allowedChatId = getProperty_("TELEGRAM_CHAT_ID");
  if (chatId !== allowedChatId) {
    try { answerCallbackQuery_(callbackId, "অনুমতি নেই।"); } catch (e) {}
    return;
  }

  if (data === "IGNORE") {
    try { answerCallbackQuery_(callbackId, "⏳ ইতিমধ্যে প্রসেস করা হচ্ছে..."); } catch (e) {}
    return;
  }

  const trendImageMatch = data.match(/^TIMG_(APPROVE|SCHEDULE|REGENERATE|PUBLISHNOW|REJECT)_(\d+)$/);
  if (trendImageMatch) {
    handleTrendImageApprovalCallback_(callbackQuery, trendImageMatch[1], Number(trendImageMatch[2]));
    return;
  }

  const imageMatch = data.match(/^IMG_(APPROVE|REGENERATE|REJECT|PUBLISHNOW|PUBLISHNOW_CONFIRM)_(\d+)$/);
  if (imageMatch) {
    handleImageApprovalCallback_(callbackQuery, imageMatch[1], Number(imageMatch[2]));
    return;
  }

  const match = data.match(/^(APPROVE|SCHEDULE|REGENERATE|REJECT)_(\d+)$/);
  if (!match) {
    try { answerCallbackQuery_(callbackId, "Invalid action."); } catch (e) {}
    return;
  }

  const action = match[1];
  const rowNumber = Number(match[2]);

  try {
    answerCallbackQuery_(callbackId, "⏳ প্রসেসিং হচ্ছে...");
  } catch (ignored) {}

  try {
    if (action !== "SCHEDULE") {
      editTelegramReplyMarkup_(chatId, message.message_id, {
        inline_keyboard: [[{ text: "⏳ প্রসেসিং হচ্ছে...", callback_data: "IGNORE" }]]
      });
    }
  } catch (ignored) {}

  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) return;

  try {
    const sheet = getSheet_();
    if (rowNumber < 2 || rowNumber > sheet.getLastRow()) return;

    const map = getHeaderMap_(sheet);
    const currentApproval = String(sheet.getRange(rowNumber, map["Approval Status"]).getValue()).trim();

    if (currentApproval === "APPROVED" || currentApproval === "REJECTED" || currentApproval === "SCHEDULED") {
      editTelegramReplyMarkup_(chatId, message.message_id, { inline_keyboard: [] });
      return;
    }

    const currentStatus = String(sheet.getRange(rowNumber, map["Status"]).getValue()).trim();
    if (currentStatus !== "PENDING_APPROVAL" && currentStatus !== "PROCESSING") {
      editTelegramReplyMarkup_(chatId, message.message_id, { inline_keyboard: [] });
      return;
    }

    if (action === "SCHEDULE") {
      const cache = CacheService.getScriptCache();
      cache.put("pending_schedule_" + chatId, String(rowNumber), 600);
      setCell_(sheet, rowNumber, "Telegram Message ID", message.message_id);

      editTelegramReplyMarkup_(chatId, message.message_id, {
        inline_keyboard: [[{ text: "⏰ নিচে সময় লিখে পাঠান...", callback_data: "IGNORE" }]]
      });

      const nowBd = Utilities.formatDate(new Date(), "Asia/Dhaka", "yyyy-MM-dd hh:mm a");
      sendTelegramMessage_(
        chatId,
        "⏰ <b>Row " + rowNumber + " শিডিউল করতে সময় লিখে পাঠান:</b>\n" +
        "<i>(বর্তমান বাংলাদেশ সময়: " + nowBd + ")</i>\n\n" +
        "✅ <b>যেকোনো সহজ ফরম্যাটে লিখতে পারেন:</b>\n" +
        "• <code>8:30 PM</code> বা <code>20:30</code>\n" +
        "• <code>tomorrow 10:00 AM</code> বা <code>কাল সকাল ১০টা</code>\n" +
        "• <code>2026-11-23 20:00</code> বা <code>23/11/2026 8:00 PM</code>"
      );
      return;
    }

    if (action === "REGENERATE") {
      setCells_(sheet, rowNumber, {
        "Approval Status": "PENDING",
        "Status": "SCRIPT_READY",
        "Video Status": "PENDING",
        "Telegram Video File ID": "",
        "Telegram Message ID": "",
        "Last Error": ""
      });

      let regenTriggered = false;
      try {
        regenTriggered = triggerGitHubWorkflow_(CONFIG.GITHUB_WORKFLOW_FILE);
      } catch (genErr) {
        Logger.log("Regenerate Dispatch Error: " + genErr.message);
        setCell_(sheet, rowNumber, "Last Error", "Regenerate Dispatch Error: " + String(genErr.message).substring(0, 500));
      }

      const regenBadge = regenTriggered
        ? "🔄 REGENERATE শুরু হয়েছে (নতুন ভিডিও তৈরি হচ্ছে)..."
        : "🔄 REGENERATE কিউতে যুক্ত হয়েছে।";

      if (message.caption !== undefined) {
        const baseCaption = String(message.caption).substring(0, 900);
        editTelegramMessageCaption_(
          chatId,
          message.message_id,
          baseCaption + "\n\n<b>Status:</b> " + regenBadge
        );
      } else {
        const baseText = String(message.text || "Video Review").substring(0, 3800);
        editTelegramMessageText_(
          chatId,
          message.message_id,
          baseText + "\n\n<b>Status:</b> " + regenBadge
        );
      }

      Logger.log("Row " + rowNumber + " => REGENERATE triggered (" + regenTriggered + ")");
      return;
    }

    const approvalStatus = action === "APPROVE" ? "APPROVED" : "REJECTED";
    const overallStatus = action === "APPROVE" ? "APPROVED" : "REJECTED";

    setCells_(sheet, rowNumber, {
      "Approval Status": approvalStatus,
      "Status": overallStatus,
      "Telegram Message ID": message.message_id
    });

    let publishTriggered = false;
    if (action === "APPROVE") {
      try {
        publishTriggered = triggerGitHubWorkflow_(CONFIG.GITHUB_PUBLISH_WORKFLOW_FILE);
      } catch (pubErr) {
        Logger.log("Instant Publish Dispatch Error: " + pubErr.message);
        setCell_(sheet, rowNumber, "Last Error", "Publish Dispatch Error: " + String(pubErr.message).substring(0, 500));
      }
    }

    const badge = action === "APPROVE"
      ? (publishTriggered ? "✅ APPROVED (ইনস্ট্যান্ট পাবলিশ শুরু হয়েছে 🚀)" : "✅ APPROVED (শিডিউল অনুযায়ী পাবলিশ হবে)")
      : "❌ REJECTED";

    if (message.caption !== undefined) {
      const baseCaption = String(message.caption).substring(0, 900);
      editTelegramMessageCaption_(
        chatId,
        message.message_id,
        baseCaption + "\n\n<b>Status:</b> " + badge
      );
    } else {
      const baseText = String(message.text || "Video Review").substring(0, 3800);
      editTelegramMessageText_(
        chatId,
        message.message_id,
        baseText + "\n\n<b>Status:</b> " + badge
      );
    }

    Logger.log("Row " + rowNumber + " => " + approvalStatus);
  } catch (err) {
    Logger.log("Approval Callback Error: " + err.message);
    try {
      sendTelegramMessage_(chatId, "⚠️ বাটন প্রসেস করতে সমস্যা হয়েছে: " + escapeHtml_(err.message));
    } catch (ignored) {}
  } finally {
    lock.releaseLock();
  }
}

// ============================================================
// 13. GEMINI SCRIPT GENERATOR (TTS & THUMBNAIL OPTIMIZED BANGLA)
// ============================================================

function callGeminiForShorts_(title, content, options) {
  const opts = options || {};
  const apiKey = getProperty_("GEMINI_API_KEY");

  const extraNoLinkRule = opts.noLinkOrPostMention
    ? "- এই বিষয়ের সাথে ওয়েবসাইটের কোনো পোস্ট নেই। তাই স্ক্রিপ্ট, CTA বা অন্য কোনোখানে কোনো লিংক, ওয়েবসাইট, ব্লগ বা পোস্টের উল্লেখ করবে না।\n\n"
    : "";

  const prompt =
    "তুমি বাংলাদেশের একজন অভিজ্ঞ, জনপ্রিয়, বিশ্বাসযোগ্য ও দক্ষ বাংলা ইনফরমেশন কনটেন্ট ক্রিয়েটর, প্রফেশনাল ভিডিও স্ক্রিপ্ট রাইটার এবং ভয়েসওভার নির্দেশক। তুমি তথ্যনির্ভর, আকর্ষণীয়, শ্রুতিমধুর ও উচ্চমানের বাংলা শর্ট ভিডিওর স্ক্রিপ্ট তৈরি করবে। তোমার প্রধান লক্ষ্য হলো দর্শককে সঠিক তথ্য দেওয়া, সহজ ভাষায় বিষয় বোঝানো এবং ভিডিওটি শেষ পর্যন্ত দেখার আগ্রহ তৈরি করা। তথ্যের নির্ভুলতা ও বিশ্বাসযোগ্যতা সব ধরনের আকর্ষণীয় উপস্থাপনার চেয়ে বেশি গুরুত্বপূর্ণ।\n\n" +

    extraNoLinkRule +

    "বিষয়/শিরোনাম: " + title + "\n\n" +
    "বিষয়ের বিবরণ: " + content + "\n\n" +

    "প্রথমে প্রদত্ত কনটেন্ট মনোযোগ দিয়ে বিশ্লেষণ করবে। এরপর নিচের সব নির্দেশনা অনুসরণ করে চূড়ান্ত স্ক্রিপ্ট তৈরি করবে।\n\n" +

    "১. তথ্যের নির্ভুলতা ও ভুল তথ্য প্রতিরোধ (সর্বোচ্চ অগ্রাধিকার):\n" +
    "- প্রদত্ত তথ্যের অর্থ ও নির্ভুলতা বজায় রাখবে। নিজের অনুমান, সাধারণ জ্ঞান বা অতিরঞ্জিত দাবি থেকে ভুয়া বা ভিত্তিহীন তথ্য যোগ করবে না।\n" +
    "- সংখ্যা, তারিখ, টাকার পরিমাণ, শতাংশ, সময়সীমা, শর্ত, নাম ও প্রতিষ্ঠানের নাম যথাসম্ভব নির্ভুল রাখবে।\n" +
    "- কোনো তথ্যের যথেষ্ট ভিত্তি না থাকলে সেটি ব্যবহার না করাই সঠিক সিদ্ধান্ত।\n\n" +

    "২. দৈর্ঘ্য, শব্দসংখ্যা ও উপস্থাপনার গতি:\n" +
    "- ভয়েসওভারের মূল বক্তব্য সাধারণত ৩৮ থেকে ৪৫ সেকেন্ডের উপযোগী হবে (শেষের আউট্রোসহ মোট ভিডিও যেন প্রায় ৫০–৫৫ সেকেন্ডের মধ্যে থাকে)।\n" +
    "- আনুমানিক ৮৫ থেকে ১০৫টি সহজ বাংলা শব্দ ব্যবহার করবে।\n" +
    "- অপ্রয়োজনীয় ভূমিকা, পুনরাবৃত্তি, অতিরিক্ত ব্যাখ্যা ও ফাঁকা কথা বাদ দেবে।\n\n" +

    "৩. শতভাগ বাংলা ভয়েসওভার ও শুদ্ধ উচ্চারণ:\n" +
    "- voiceover_script-এ ইংরেজি বর্ণমালার A-Z বা a-z-এর কোনো অক্ষর থাকবে না।\n" +
    "- সব ইংরেজি শব্দ, ব্র্যান্ড, প্রতিষ্ঠান, প্রযুক্তিগত শব্দ ও সংক্ষিপ্ত রূপ প্রচলিত এবং সহজবোধ্য বাংলা উচ্চারণে লিখবে।\n" +
    "- সংখ্যাগুলো সম্ভব হলে বাংলা কথায় লিখবে, যাতে বাংলা এআই ভয়েসে স্বাভাবিক উচ্চারণ হয়।\n\n" +

    "৪. শক্তিশালী, স্বাভাবিক ও বিশ্বাসযোগ্য হুক:\n" +
    "- প্রথম বাক্যেই দর্শকের বাস্তব সমস্যা, প্রয়োজন, প্রশ্ন বা গুরুত্বপূর্ণ তথ্য তুলে ধরবে।\n" +
    "- দ্বিতীয় বাক্যে বিষয়টি জানার আগ্রহ তৈরি করবে, তবে অযৌক্তিক কৌতূহল বা অতিরঞ্জন করবে না।\n" +
    "- 'আসসালামু আলাইকুম', 'আজকের ভিডিওতে আমরা জানব', 'বন্ধুরা আপনারা কি জানেন' বা এ ধরনের গতানুগতিক সূচনা ব্যবহার করবে না।\n\n" +

    "৫. মূল তথ্য নির্বাচন ও ধারাবাহিক উপস্থাপনা:\n" +
    "- শর্ট ভিডিওর জন্য সবচেয়ে প্রয়োজনীয় ৩ থেকে ৪টি তথ্য নির্বাচন করবে।\n" +
    "- হুকের পর দ্রুত মূল বিষয় বা করণীয়তে চলে যাবে।\n" +
    "- একই তথ্য বারবার বলবে না।\n\n" +

    "৬. প্রাকৃতিক, শ্রুতিমধুর ও প্রফেশনাল ভয়েসওভার:\n" +
    "- ভাষা হবে সাবলীল, প্রাণবন্ত, মার্জিত, সহজবোধ্য এবং কথোপকথনের মতো স্বাভাবিক।\n" +
    "- ছোট ও মাঝারি দৈর্ঘ্যের বাক্য ব্যবহার করবে।\n\n" +

    "৭. স্মার্ট ও স্বাভাবিক কল-টু-অ্যাকশন (CTA):\n" +
    (opts.noLinkOrPostMention
      ? "- শেষ বাক্যে কোনো লিংক, ডেসক্রিপশন, কমেন্ট বা ওয়েবসাইটের কথা বলবে না; শুধু বিষয়টি নিয়ে সতর্ক বা সচেতন থাকার স্বাভাবিক সমাপ্তি দেবে।\n\n"
      : "- স্ক্রিপ্টের শেষ বাক্যে দর্শককে বিস্তারিত গাইড পড়ার জন্য উৎসাহিত করবে এবং প্রয়োজন অনুযায়ী ডেসক্রিপশন, কমেন্ট বা গুগলে 'হোম বিডি ইনফো ডট কম' সার্চ করার কথা বলতে পারবে।\n\n") +

    "৮. পরিষ্কার ও সরাসরি ভয়েসওভার টেক্সট:\n" +
    "- voiceover_script-এ শুধু সরাসরি পড়ে শোনানোর উপযোগী বক্তব্য থাকবে।\n" +
    "- কোনো ইমোজি, হ্যাশট্যাগ, বুলেট পয়েন্ট, নম্বরযুক্ত তালিকা বা ব্র্যাকেটের নির্দেশনা থাকবে না।\n\n" +

    "৯. আকর্ষণীয় ভিডিও টাইটেল ও থাম্বনেইল শিরোনাম (shorts_title):\n" +
    "- সাধারণত ৪ থেকে ৬টি সহজ বাংলা শব্দের মধ্যে রাখবে।\n" +
    "- শিরোনাম অবশ্যই ভয়েসওভারের মূল বক্তব্যের সঙ্গে সামঞ্জস্যপূর্ণ হবে।\n\n" +

    "১০. প্রাসঙ্গিক স্টক ভিডিও সার্চ কিওয়ার্ড (keywords):\n" +
    "- ঠিক ৩টি English stock video search keyword দেবে।\n" +
    "- প্রতিটি কিওয়ার্ড ১ থেকে ৩টি সহজ English শব্দের মধ্যে হবে।\n\n" +

    "১২. JSON আউটপুটের কঠোর নিয়ম:\n" +
    "- শুধু Valid JSON দেবে।\n" +
    '{\n  "shorts_title": "...",\n  "voiceover_script": "...",\n  "keywords": ["keyword 1", "keyword 2", "keyword 3"]\n}';

  const payload = {
    contents: [{ parts: [{ text: prompt }] }],
    generationConfig: {
      responseMimeType: "application/json",
      temperature: 0.65
    }
  };

  let fetchOptions = {
    method: "post",
    contentType: "application/json",
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  };

  const modelsToTry = [CONFIG.GEMINI_MODEL]
    .concat(Array.isArray(CONFIG.GEMINI_FALLBACK_MODELS) ? CONFIG.GEMINI_FALLBACK_MODELS : [])
    .filter(Boolean);

  const maxRetries = 3;
  let lastError = null;
  let responseText = "";

  for (let m = 0; m < modelsToTry.length; m++) {
    const modelName = modelsToTry[m];
    const apiUrl =
      "https://generativelanguage.googleapis.com/v1beta/models/" +
      encodeURIComponent(modelName) +
      ":generateContent?key=" +
      encodeURIComponent(apiKey);

    let modelSucceeded = false;

    for (let attempt = 0; attempt <= maxRetries; attempt++) {
      const response = UrlFetchApp.fetch(apiUrl, fetchOptions);
      const code = response.getResponseCode();
      responseText = response.getContentText();

      if (code === 200) {
        modelSucceeded = true;
        break;
      }

      lastError = new Error("Gemini API Error (" + code + ") [" + modelName + "]: " + responseText.substring(0, 1200));
      const isTemporary = code === 503 || code === 429 || code >= 500;

      if (!isTemporary || attempt === maxRetries) {
        Logger.log("Gemini model " + modelName + " failed with HTTP " + code);
        break;
      }

      const waitMs = Math.pow(2, attempt) * 2000;
      Logger.log("Gemini model " + modelName + " returned " + code + ". Retrying in " + (waitMs / 1000) + "s...");
      Utilities.sleep(waitMs);
    }

    if (modelSucceeded) {
      break;
    }
  }

  if (!responseText) {
    throw lastError || new Error("Gemini API থেকে কোনো রেসপন্স পাওয়া যায়নি।");
  }

  const data = JSON.parse(responseText);
  if (data.error) {
    throw lastError || new Error("Gemini API Error (" + (data.error.code || "") + "): " + (data.error.message || responseText));
  }

  if (!data.candidates || !data.candidates.length) {
    throw new Error("Gemini কোনো Candidate Result দেয়নি।");
  }

  const candidate = data.candidates[0];
  const parts = candidate.content && candidate.content.parts ? candidate.content.parts : [];

  let extractedText = "";
  parts.forEach(part => {
    if (part.text && !part.thought) {
      extractedText += part.text;
    }
  });

  if (!extractedText) {
    throw new Error("Gemini থেকে কোনো Script পাওয়া যায়নি।");
  }

  extractedText = extractedText.replace(/```json/gi, "").replace(/```/g, "").trim();
  const parsed = JSON.parse(extractedText);

  const shortsTitle = String(parsed.shorts_title || title).trim();
  const rawVoiceoverScript = String(parsed.voiceover_script || "").trim();
  const voiceoverScript = sanitizeVoiceoverText_(rawVoiceoverScript, {
    stripSiteMentions: Boolean(opts.stripSiteMentions)
  });

  if (!voiceoverScript) {
    throw new Error("Gemini Voiceover Script খালি দিয়েছে।");
  }

  let keywords = Array.isArray(parsed.keywords)
    ? parsed.keywords.map(value => String(value).trim()).filter(Boolean).slice(0, 3)
    : [];

  if (!keywords.length) {
    keywords = ["bangladesh information", "mobile browsing", "document verification"];
  }

  return {
    shorts_title: shortsTitle,
    voiceover_script: voiceoverScript,
    keywords: keywords
  };
}

// ============================================================
// 14. GITHUB ACTIONS DISPATCH (GENERATE & PUBLISH)
// ============================================================

function triggerGitHubWorkflow_(workflowFileName) {
  const wfFile = workflowFileName || CONFIG.GITHUB_WORKFLOW_FILE;
  const token = getProperty_("GITHUB_TOKEN");
  const url =
    "https://api.github.com/repos/" +
    CONFIG.GITHUB_REPO +
    "/actions/workflows/" +
    wfFile +
    "/dispatches";

  const response = UrlFetchApp.fetch(url, {
    method: "post",
    headers: {
      Authorization: "Bearer " + token,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28"
    },
    contentType: "application/json",
    payload: JSON.stringify({ ref: CONFIG.GITHUB_BRANCH }),
    muteHttpExceptions: true
  });

  const code = response.getResponseCode();
  if (code !== 204) {
    throw new Error(
      "GitHub Workflow Dispatch Failed (" + wfFile + " - " + code + "): " + response.getContentText().substring(0, 1000)
    );
  }
  Logger.log("GitHub Actions Workflow (" + wfFile + ") successfully dispatched.");
  return true;
}

// ============================================================
// 15-21. TELEGRAM & TEST HELPERS
// ============================================================

function telegramApi_(method, payload) {
  const token = getProperty_("TELEGRAM_BOT_TOKEN");
  const host = "https://api." + "telegram.org";
  const url = host + "/bot" + token + "/" + method;
  const response = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  });
  const responseText = response.getContentText();
  let result;
  try {
    result = JSON.parse(responseText);
  } catch (err) {
    throw new Error("Telegram response JSON invalid.");
  }
  if (!result.ok) {
    throw new Error("Telegram API Error: " + (result.description || responseText));
  }
  return result;
}

function sendTelegramMessage_(chatId, text, replyMarkup) {
  const payload = {
    chat_id: String(chatId),
    text: text,
    parse_mode: "HTML"
  };
  if (replyMarkup) payload.reply_markup = replyMarkup;
  return telegramApi_("sendMessage", payload);
}

function answerCallbackQuery_(callbackQueryId, text) {
  return telegramApi_("answerCallbackQuery", {
    callback_query_id: callbackQueryId,
    text: String(text || "")
  });
}

function editTelegramReplyMarkup_(chatId, messageId, replyMarkup) {
  return telegramApi_("editMessageReplyMarkup", {
    chat_id: String(chatId),
    message_id: messageId,
    reply_markup: replyMarkup || { inline_keyboard: [] }
  });
}

function editTelegramMessageText_(chatId, messageId, newText) {
  return telegramApi_("editMessageText", {
    chat_id: String(chatId),
    message_id: messageId,
    text: newText,
    parse_mode: "HTML",
    reply_markup: { inline_keyboard: [] }
  });
}

function editTelegramMessageCaption_(chatId, messageId, newCaption) {
  return telegramApi_("editMessageCaption", {
    chat_id: String(chatId),
    message_id: messageId,
    caption: newCaption,
    parse_mode: "HTML",
    reply_markup: { inline_keyboard: [] }
  });
}

function testTelegramBot() {
  const chatId = getProperty_("TELEGRAM_CHAT_ID");
  const text = "🎬 <b>Bangla Shorts Bot - Test Message</b>\n\nGoogle Apps Script Telegram connection সফল।";
  const result = sendTelegramMessage_(chatId, text);
  Logger.log(JSON.stringify(result));
}

function testShortsSystem() {
  validateConfiguration();
  const sheet = getSheet_();
  const map = getHeaderMap_(sheet);
  Logger.log("Spreadsheet: " + getSpreadsheet_().getName());
  Logger.log("Worksheet: " + sheet.getName());
  Logger.log("Total Columns: " + Object.keys(map).length);
  Logger.log("System configuration test successful.");
}

function checkTelegramUpdates() {
  // Use UserLock here: callback handlers use ScriptLock internally.
  // Separate lock types avoid nested ScriptLock deadlocks during polling.
  const lock = LockService.getUserLock();
  if (!lock.tryLock(5000)) {
    Logger.log("Telegram polling skipped: another script execution is active.");
    return;
  }
  try {
    const token = getProperty_("TELEGRAM_BOT_TOKEN");
    const props = PropertiesService.getScriptProperties();
    const lastOffset = Number(props.getProperty("TG_LAST_OFFSET") || "0");
    const baseUrl = "https://api." + "telegram.org/bot" + token + "/";

    // This project uses a one-minute polling trigger. getUpdates is incompatible
    // with an active webhook; disable it safely without dropping pending updates.
    const webhookResponse = UrlFetchApp.fetch(baseUrl + "getWebhookInfo", { muteHttpExceptions: true });
    const webhookInfo = JSON.parse(webhookResponse.getContentText());
    if (!webhookInfo.ok) throw new Error("Telegram getWebhookInfo failed: " + (webhookInfo.description || webhookResponse.getContentText()));
    if (webhookInfo.result && webhookInfo.result.url) {
      const deleteResponse = UrlFetchApp.fetch(baseUrl + "deleteWebhook?drop_pending_updates=false", { muteHttpExceptions: true });
      const deleteResult = JSON.parse(deleteResponse.getContentText());
      if (!deleteResult.ok) throw new Error("Could not disable Telegram webhook: " + (deleteResult.description || deleteResponse.getContentText()));
      Logger.log("Telegram webhook disabled; pending updates preserved for polling.");
    }

    const res = UrlFetchApp.fetch(baseUrl + "getUpdates?offset=" + (lastOffset + 1) + "&limit=10&timeout=0", { muteHttpExceptions: true });
    const data = JSON.parse(res.getContentText());
    if (!data.ok) throw new Error("Telegram getUpdates failed: " + (data.description || res.getContentText()));
    if (!Array.isArray(data.result) || !data.result.length) {
      Logger.log("Telegram polling: no new updates.");
      return;
    }

    for (const update of data.result) {
      if (isDuplicateTelegramUpdate_(update)) {
        props.setProperty("TG_LAST_OFFSET", String(update.update_id));
        continue;
      }
      try {
        if (update.message && update.message.text) handleTelegramCommand_(update.message);
        if (update.callback_query) handleApprovalCallback_(update.callback_query);
        markTelegramUpdateProcessed_(update);
        props.setProperty("TG_LAST_OFFSET", String(update.update_id));
      } catch (updateError) {
        Logger.log("Telegram update " + update.update_id + " failed; offset not advanced: " + updateError.stack);
        break;
      }
    }
  } catch (err) {
    Logger.log("Telegram polling error: " + err.stack);
    throw err;
  } finally {
    lock.releaseLock();
  }
}

// ============================================================
// FACEBOOK IMAGE AUTOMATION - SEPARATE SHEETS
// This module is isolated; Shorts_Queue and existing functions remain unchanged.
// ============================================================

const IMAGE_QUEUE_HEADERS = [
  "Task ID", "Source Row", "Post ID", "Post Title", "Voiceover Script",
  "Post URL", "Reel Published At", "Image Number", "Scheduled At UTC",
  "Status", "Image SHA256", "Facebook Photo ID", "Facebook Post ID",
  "Caption", "Attempt Count", "Last Error", "Card JSON", "Telegram Message ID", "Preview Sent At UTC", "Facebook Reel URL",
  "Image Release ID", "Image Release Tag", "Image Release Status"
];

const IMAGE_REGISTRY_HEADERS = [
  "Image SHA256", "Task ID", "Source Row", "Image Number",
  "Facebook Post ID", "Published At UTC", "Duplicate Check"
];

/**
 * Run once from Apps Script editor if you want to create the two tabs manually.
 * The GitHub worker also creates them automatically if they do not exist.
 * Existing Shorts_Queue is never edited by this function.
 */
function setupImageAutomationSheets() {
  const ss = getSpreadsheet_();
  const specs = [
    { name: "Image_Queue", headers: IMAGE_QUEUE_HEADERS, color: "#0b6b53" },
    { name: "Image_Publication_Registry", headers: IMAGE_REGISTRY_HEADERS, color: "#8a4b08" }
  ];

  specs.forEach(spec => {
    let sheet = ss.getSheetByName(spec.name);
    if (!sheet) sheet = ss.insertSheet(spec.name);

    const lastRow = sheet.getLastRow();
    const lastCol = sheet.getLastColumn();
    if (lastRow === 0 || lastCol === 0) {
      sheet.getRange(1, 1, 1, spec.headers.length).setValues([spec.headers]);
    } else {
      const existing = sheet.getRange(1, 1, 1, Math.max(lastCol, spec.headers.length)).getValues()[0];
      const existingHeaders = existing.map(v => String(v || "").trim()).filter(Boolean);
      const isCompatiblePrefix = existingHeaders.length <= spec.headers.length &&
        existingHeaders.every((h, i) => h === spec.headers[i]);
      if (!isCompatiblePrefix) {
        throw new Error(spec.name + " শীটের Header ভিন্ন। নিরাপত্তার জন্য বিদ্যমান ডেটা পরিবর্তন করা হয়নি।");
      }
      if (existingHeaders.length < spec.headers.length) {
        sheet.getRange(1, 1, 1, spec.headers.length).setValues([spec.headers]);
      }
    }

    sheet.getRange(1, 1, 1, spec.headers.length)
      .setFontWeight("bold")
      .setBackground(spec.color)
      .setFontColor("#ffffff")
      .setHorizontalAlignment("center")
      .setVerticalAlignment("middle")
      .setWrap(true);
    sheet.setFrozenRows(1);
    sheet.setRowHeight(1, 42);
    spec.headers.forEach((h, i) => sheet.setColumnWidth(i + 1, Math.min(300, Math.max(130, h.length * 9))));
  });

  Logger.log("Image_Queue এবং Image_Publication_Registry প্রস্তুত। Shorts_Queue অপরিবর্তিত আছে।");
}


// ============================================================
// IMAGE PREVIEW APPROVAL - isolated from existing Shorts buttons
// ============================================================
function handleImageApprovalCallback_(callbackQuery, action, rowNumber) {
  const message = callbackQuery.message;
  const chatId = String(message.chat.id);
  try {
    answerCallbackQuery_(callbackQuery.id,
      action === "PUBLISHNOW" ? "তাৎক্ষণিক প্রকাশের নির্দেশ গ্রহণ করা হয়েছে।" :
      action === "PUBLISHNOW_CONFIRM" ? "তাৎক্ষণিক প্রকাশের নির্দেশ গ্রহণ করা হয়েছে।" :
      action === "APPROVE" ? "অনুমোদনের অনুরোধ গ্রহণ করা হয়েছে।" :
      action === "REGENERATE" ? "নতুন ছবি তৈরির অনুরোধ গ্রহণ করা হয়েছে।" :
      "বাতিলের অনুরোধ গ্রহণ করা হয়েছে।");
  } catch (e) { Logger.log("Callback acknowledgement: " + e.message); }

  if (chatId !== getProperty_("TELEGRAM_CHAT_ID")) {
    sendTelegramMessage_(chatId, "এই বাটন ব্যবহারের অনুমতি নেই।");
    return;
  }

  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    sendTelegramMessage_(chatId, "ছবির Queue এখন ব্যস্ত। কিছুক্ষণ পর আবার চেষ্টা করুন।");
    return;
  }

  try {
    const sheet = getSpreadsheet_().getSheetByName("Image_Queue");
    if (!sheet || rowNumber < 2 || rowNumber > sheet.getLastRow()) throw new Error("Image task পাওয়া যায়নি।");
    const headers = sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0].map(String);
    const map = {};
    headers.forEach((h, i) => { map[h] = i + 1; });
    if (!map["Status"]) throw new Error("Image_Queue-তে Status কলাম পাওয়া যায়নি।");
    const status = String(sheet.getRange(rowNumber, map["Status"]).getValue() || "");
    if (status !== "PENDING_APPROVAL") {
      sendTelegramMessage_(chatId, "এই ছবিটি ইতিমধ্যে প্রসেস হয়েছে। বর্তমান Status: " + status);
      return;
    }

    const next = action === "APPROVE" ? "APPROVED" :
      (action === "PUBLISHNOW" || action === "PUBLISHNOW_CONFIRM") ? "PUBLISH_NOW" :
      action === "REGENERATE" ? "REGENERATE_REQUESTED" : "REJECTED";
    sheet.getRange(rowNumber, map["Status"]).setValue(next);

    let workerStarted = false;
    if (action === "APPROVE" || action === "PUBLISHNOW" || action === "PUBLISHNOW_CONFIRM" || action === "REGENERATE") {
      try { workerStarted = triggerGitHubWorkflow_("facebook_image_posts.yml"); }
      catch (e) { Logger.log("Image worker dispatch failed; scheduled workflow remains fallback: " + e.message); }
    }

    editTelegramReplyMarkup_(chatId, message.message_id, { inline_keyboard: [] });
    const labels = {
      APPROVED: workerStarted ? "✅ অনুমোদিত — নির্ধারিত সময়ে Queue থেকে প্রকাশ হবে।" : "✅ অনুমোদিত — Queue-তে আছে; Scheduler প্রকাশ করবে।",
      PUBLISH_NOW: workerStarted ? "⚡ তাৎক্ষণিক প্রকাশের নির্দেশ পাঠানো হয়েছে।" : "⚡ তাৎক্ষণিক প্রকাশ Queue-তে রাখা হয়েছে; Worker আবার চেষ্টা করবে।",
      REGENERATE_REQUESTED: "🔄 নতুন ছবি তৈরির অনুরোধ নেওয়া হয়েছে।",
      REJECTED: "❌ ছবিটি বাতিল করা হয়েছে।"
    };
    editTelegramMessageCaption_(chatId, message.message_id,
      String(message.caption || "Home BD Info Image") + "\n\n" + labels[next]);
  } catch (err) {
    Logger.log("Image approval callback error: " + err.stack);
    sendTelegramMessage_(chatId, "ছবির অনুরোধ প্রসেস করা যায়নি: " + err.message);
  } finally {
    lock.releaseLock();
  }
}


// Separate approval handler for Trend_Image_Queue. Does not touch Shorts_Queue.
function handleTrendImageApprovalCallback_(callbackQuery, action, rowNumber) {
  const message = callbackQuery.message || {};
  const chatId = String(message.chat && message.chat.id || "");
  let callbackAnswered = false;
  const acknowledge = (value) => {
    if (callbackAnswered) return;
    try { answerCallbackQuery_(callbackQuery.id, value); callbackAnswered = true; }
    catch (e) { Logger.log("Trend image callback acknowledgement failed: " + e.message); }
  };

  if (!chatId || chatId !== getProperty_("TELEGRAM_CHAT_ID")) {
    acknowledge("অনুমতি নেই।");
    return;
  }

  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    acknowledge("Queue ব্যস্ত; কিছুক্ষণ পর আবার চেষ্টা করুন।");
    return;
  }

  try {
    const sheet = getSpreadsheet_().getSheetByName("Trend_Image_Queue");
    if (!sheet) throw new Error("Trend_Image_Queue শীট পাওয়া যায়নি।");
    if (rowNumber < 2 || rowNumber > sheet.getLastRow()) throw new Error("Trend image row পাওয়া যায়নি: " + rowNumber);
    const headers = sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0].map(h => String(h || "").trim());
    const map = {};
    headers.forEach((h, i) => { if (h) map[h] = i + 1; });
    if (!map["Status"]) throw new Error("Trend_Image_Queue-তে Status কলাম নেই।");

    const statusCell = sheet.getRange(rowNumber, map["Status"]);
    const currentStatus = String(statusCell.getValue() || "").trim().toUpperCase();
    if (currentStatus !== "PENDING_APPROVAL") {
      acknowledge("এই কাজটি ইতিমধ্যে প্রসেস হয়েছে: " + (currentStatus || "খালি"));
      return;
    }

    const next = (action === "APPROVE" || action === "SCHEDULE") ? "APPROVED" :
      action === "REGENERATE" ? "REGENERATE_REQUESTED" :
      action === "PUBLISHNOW" ? "PUBLISH_NOW" :
      action === "REJECT" ? "REJECTED" : "";
    if (!next) throw new Error("অজানা Trend Image action: " + action);

    statusCell.setValue(next);
    SpreadsheetApp.flush();

    let dispatchMessage = "";
    if (next !== "REJECTED") {
      try {
        triggerGitHubWorkflow_("facebook_image_posts.yml");
        dispatchMessage = "GitHub Worker চালুর নির্দেশ পাঠানো হয়েছে।";
      } catch (dispatchError) {
        dispatchMessage = "Worker dispatch হয়নি; নির্ধারিত Scheduler আবার চেষ্টা করবে।";
        Logger.log("Trend image worker dispatch failed: " + dispatchError.stack);
      }
    }

    const statusText = next === "APPROVED" ?
      (action === "SCHEDULE" ? "🗓️ সিডিউল অনুমোদিত — নির্ধারিত সময়ে প্রকাশ হবে।" : "✅ অনুমোদিত — Queue থেকে নির্ধারিত সময়ে প্রকাশ হবে।") :
      next === "PUBLISH_NOW" ? "⚡ এখনই প্রকাশের নির্দেশ Queue-তে রাখা হয়েছে।" :
      next === "REGENERATE_REQUESTED" ? "🔄 নতুন ছবি তৈরির অনুরোধ Queue-তে রাখা হয়েছে।" :
      "❌ ছবিটি বাতিল করা হয়েছে।";

    acknowledge(next === "APPROVED" ? "অনুমোদন গ্রহণ করা হয়েছে।" :
      next === "PUBLISH_NOW" ? "এখনই প্রকাশের নির্দেশ গ্রহণ করা হয়েছে।" :
      next === "REGENERATE_REQUESTED" ? "নতুন ছবি তৈরির নির্দেশ গ্রহণ করা হয়েছে।" : "ছবিটি বাতিল করা হয়েছে।");

    try { editTelegramReplyMarkup_(chatId, message.message_id, { inline_keyboard: [] }); }
    catch (e) { Logger.log("Could not remove Trend Image buttons: " + e.message); }
    try {
      editTelegramMessageCaption_(chatId, message.message_id,
        String(message.caption || "Home BD Info") + "\n\n" + statusText + (dispatchMessage ? "\n" + dispatchMessage : ""));
    } catch (e) {
      Logger.log("Could not update Trend Image caption: " + e.message);
      try { sendTelegramMessage_(chatId, statusText + (dispatchMessage ? "\n" + dispatchMessage : "")); }
      catch (notifyError) { Logger.log("Could not send status message: " + notifyError.message); }
    }
  } catch (err) {
    Logger.log("Trend image callback error: " + err.stack);
    acknowledge("প্রসেস করা যায়নি।");
    try { sendTelegramMessage_(chatId, "Trend image প্রসেস করা যায়নি: " + err.message); }
    catch (notifyError) { Logger.log("Trend Image error notification failed: " + notifyError.message); }
  } finally {
    lock.releaseLock();
  }
}
