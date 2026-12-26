"""Hebrew for the pages. A text with no entry here shows in English, so a page is never blank;
tests/test_i18n.py lists every text in the templates that still needs one.

Text written in a template is marked `_("...")`. Text the app builds in Python (alerts, notes,
plans) goes through the `tr` filter, which matches it against PATTERNS below; dates and
durations inside it are translated on the way."""
import re

from jinja2 import pass_context
from markupsafe import Markup

LANGUAGES = {"en": "English", "he": "עברית"}

# Speaks to the household in the plural, or with a verbal noun, so it never assumes anyone's gender.
HE = {
    # The phone version
    "Some funds have no balance yet. Type it on the fund page.": "לחלק מהקרנות אין עדיין יתרה. הקלידו אותה בדף הקרן.",
    "Some balances were only moved by what was bought or sold. Update them to what your broker shows now.": "חלק מהיתרות רק עודכנו לפי מה שנקנה או נמכר. עדכנו אותן למה שמופיע אצל הברוקר עכשיו.",
    "Type the balance to include this in the tax estimate.": "הקלידו את היתרה כדי לכלול את הקרן בהערכת המס.",
    "Prices aren't looked up on the phone. Type the name and today's balance.": "בטלפון לא בודקים מחירים. הקלידו שם ואת היתרה של היום.",
    "Fund number or ticker (optional)": "מספר קרן או טיקר (לא חובה)",
    "Fund number (optional)": "מספר קופה (לא חובה)",
    "Prices aren't looked up on the phone. After setup, add each fund on the Funds page with today's balance.": "בטלפון לא בודקים מחירים. אחרי ההגדרה הוסיפו כל קרן בעמוד הקרנות, עם היתרה של היום.",
    "The line grows from here: each day you open the app adds a point.": "הקו יגדל מכאן: כל יום שבו פותחים את האפליקציה מוסיף נקודה.",
    "The line grows from here: each balance you type adds a point.": "מכאן הקו גדל: כל יתרה שמקלידים מוסיפה נקודה.",
    "Balances are typed by hand: tap a fund's name to change its balance or anything else.": "את היתרות מקלידים ידנית: לחצו על שם הקרן כדי לשנות את היתרה או כל פרט אחר.",
    "Exchange rates aren't looked up on the phone, so this fund can't be saved. Add it by hand.": "בטלפון לא בודקים שערי חליפין, ולכן אי אפשר לשמור את הקרן הזו. הוסיפו אותה ידנית.",
    "Prices aren't looked up on the phone. After saving, type any missing balance on the fund's page.": "בטלפון לא בודקים מחירים. אחרי השמירה הקלידו בעמוד הקרן כל יתרה שחסרה.",
    "The file has no units, and prices aren't looked up on the phone, so type each fund's units in the preview.": "בקובץ אין יחידות, ובטלפון לא בודקים מחירים, ולכן הקלידו את היחידות של כל קרן בתצוגה המקדימה.",
    # Money taken out
    "Type an amount such as 3,000. To record money taken out, use the toggle below.": "הקלידו סכום כמו 3,000. כדי לרשום כסף שהוצא, השתמשו במתג שלמטה.",
    "That's more than usual. Did you mean {amount}?": "זה יותר מהרגיל. התכוונתם ל־{amount}?",
    "That's more than usual.": "זה יותר מהרגיל.",
    "Save the plan before approving.": "צריך לשמור את התוכנית לפני האישור.",
    "The plan changed since you opened it. Check it and approve again.": "התוכנית השתנתה מאז שפתחתם אותה. בדקו אותה ואשרו שוב.",
    "Use {amount}": "להשתמש ב־{amount}", "Yes, it's right": "כן, זה נכון",
    "Nothing to invest this month. That's fine, we'll note it.": "אין מה להשקיע החודש. זה בסדר, נרשום את זה.",
    "Your goals need {amount}": "היעדים שלכם דורשים {amount}", "last month {amount}": "בחודש שעבר {amount}",
    "We took money out this month": "הוצאנו כסף החודש", "Amount taken out": "הסכום שהוצא", "Taken from": "מאיפה", "Taken out: {amount}": "הוצאו: {amount}",
    "What was it for? (optional)": "בשביל מה? (לא חובה)", "Took out {amount} from {bucket}": "הוצאו {amount} מ{bucket}",
    # Menus
    "Monthly": "שוטף", "Overview": "סקירה", "Monthly session": "פגישה חודשית", "Calculator": "מחשבון",
    "Decision log": "יומן החלטות", "Money": "כסף", "Accounts": "חשבונות", "Net worth": "שווי נקי", "Goals": "יעדים",
    "Investments": "השקעות", "Tracks": "מסלולים", "Returns": "תשואות", "Exposure": "חשיפה", "Long view": "לטווח ארוך",
    "Pension": "פנסיה", "Year-end": "סיכום שנה", "Settings": "הגדרות", "Main": "ראשי",
    "Home": "בית", "Session": "פגישה", "More": "עוד",
    "Color theme": "ערכת צבעים", "Auto": "אוטומטי", "Light": "בהיר", "Dark": "כהה",
    # Footer
    "Signed in as {name}": "החשבון של {name}", "Activity log": "יומן פעילות", "Sign out": "יציאה", "Lock": "נעילה",
    # Disclaimer
    "This app follows the rules and targets you set. It is not investment, tax or pension advice.":
        "האפליקציה פועלת לפי הכללים והיעדים שאתם קובעים. אין בה ייעוץ השקעות, מס או פנסיה.",
    "This invite code is invalid or has expired.": "קוד ההזמנה לא תקין או שפג תוקפו.",
    "Ask the person who invited you for a new link.": "בקשו קישור חדש ממי שהזמין אתכם.",
    "this month's session": "הפגישה של החודש",
    "{name} set up this app. A good first step is {session}.": "{name} הגדירו את האפליקציה. צעד ראשון טוב הוא {session}.",
    "I understand": "הבנתי", "Tick “I understand” to continue.": "כדי להמשיך, סמנו ״הבנתי״.",
    # Language setting
    "Language": "שפה", "Each of you picks your own.": "השפה נשמרת בנפרד לכל חשבון.", "Save language": "שמירת השפה",
    # Buckets, portfolios and markets
    "Emergency fund": "קרן חירום", "Short-term savings": "חיסכון לטווח קצר", "Long-term savings": "חיסכון לטווח ארוך",
    "Keren Hishtalmut": "קרן השתלמות", "IRA": "IRA", "Long-term portfolio": "תיק לטווח ארוך",
    "Short-term portfolio": "תיק לטווח קצר", "Pension + Hishtalmut": "פנסיה והשתלמות",
    "US large-cap": "ארה״ב, חברות גדולות", "US mid-cap": "ארה״ב, חברות בינוניות", "US tech": "ארה״ב, טכנולוגיה",
    "Global": "עולמי", "Europe": "אירופה", "Israel": "ישראל", "Emerging markets": "שווקים מתעוררים", "Gold": "זהב",
    "Crypto": "קריפטו", "Bonds": "אג״ח", "Cash": "מזומן", "Other": "אחר", "Untagged": "לא מסווג",
    "Savings": "חיסכון",
    # Overview
    "Start the {month} session": "להתחיל את פגישת {month}", "Continue the {month} session": "להמשיך את פגישת {month}",
    "Year-end summary": "סיכום שנה", "Your {year} in review is ready.": "הסיכום של {year} מוכן.",
    "What you saved, what it earned and what's taxed.": "כמה חסכתם, כמה זה הרוויח ומה חייב במס.",
    "See {year}": "לסיכום {year}",
    "At retirement, expected": "בפרישה, בתרחיש הצפוי", "in {duration}": "בעוד {duration}",
    "Range {low} to {high}": "טווח: {low} עד {high}", "about {amount} a month": "בערך {amount} בחודש",
    "What if?": "מה אם?", "Ours to use": "זמין לנו", "When you can use it": "מתי אפשר להשתמש",
    "Emergency fund and short-term savings": "קרן חירום וחיסכון לטווח קצר",
    "Long-term savings and unlocked Hishtalmut funds": "חיסכון לטווח ארוך וקרנות השתלמות נזילות",
    "Pension, IRA and Hishtalmut funds still locked": "פנסיה, IRA וקרנות השתלמות שעדיין לא נזילות",
    "Available now": "זמין עכשיו", "Invested, can sell": "מושקע, אפשר למכור", "Locked": "נעול",
    "Savings only. Other assets and debts are on {page}.": "חסכונות בלבד. נכסים וחובות אחרים נמצאים ב{page}.",
    "{amount} unlocks in {year}": "{amount} ישתחררו ב־{year}",
    "today": "היום", "this month": "החודש", "since {date}": "מאז {date}", "estimate": "הערכה",
    "With pension": "כולל פנסיה", "After tax, without pension (estimate)": "אחרי מס, בלי פנסיה (הערכה)",
    "Savings over time": "החיסכון לאורך זמן",
    "The line grows from here: the daily estimate adds a point each day.":
        "הקו יגדל מכאן: ההערכה היומית מוסיפה נקודה בכל יום.",
    "Add your {fund} or set its monthly deposits in {settings} to see a projection.":
        "כדי לראות תחזית, הוסיפו את {fund} או הגדירו את ההפקדות החודשיות ב{settings}.",
    "pension fund": "קרן הפנסיה",
    "Set the years to retirement on the {settings} page to see a projection.":
        "כדי לראות תחזית, הגדירו את מספר השנים עד הפרישה בעמוד {settings}.",
    "Enter your balances on the {accounts} page and the chart starts today.":
        "הזינו יתרות בעמוד {accounts}, והגרף יתחיל מהיום.",
    "Chart range": "טווח הגרף", "1 year": "שנה", "All time": "מההתחלה", "Retirement": "פרישה",
    "Needs attention": "דורש טיפול", "Nothing right now.": "אין כרגע כלום.", "Breakdown": "חלוקה",
    "Buckets": "לפי ייעוד", "No goals yet. {add} to see your progress here.": "עדיין אין יעדים. {add} כדי לראות כאן את ההתקדמות.",
    "Add a goal": "הוספת יעד", "Nothing to show yet.": "אין עדיין מה להציג.",
    "No amount set yet": "עוד לא נקבע סכום", "Reached": "הושג",
    "No recent saving toward it, so no pace yet": "לא נחסך לטובתו לאחרונה, אז אין עדיין קצב",
    "it was added": "שנוסף",
    # Chart
    "Dashed: no balances or prices were recorded then.": "קו מקווקו: לא נרשמו אז יתרות או מחירים.",
    "Today": "היום",
    # Monthly session
    "Steps": "שלבים", "Balances": "יתרות", "Amount": "סכום", "Split": "חלוקה", "Buy": "קנייה", "Approve": "אישור",
    "{month} is done": "{month} הסתיים", "Approved by {names} on {date}. This month is locked.":
        "אושר על ידי {names} ב־{date}. החודש נעול.",
    "Invested this month": "הושקע החודש", "Transfers and purchases to make": "העברות וקניות לביצוע",
    "Tick each one once it's done. A purchase adds its units and the money to that fund, so its balance and profit or loss stay right.":
        "סמנו כל שורה אחרי הביצוע. קנייה מוסיפה את היחידות ואת הכסף לקרן, כך שהיתרה והרווח או ההפסד נשארים נכונים.",
    "Mark as not done": "סימון כלא בוצע", "Mark as done": "סימון כבוצע", "Added to the fund.": "נוסף לקרן.",
    "Which fund?": "לאיזו קרן?", "Nowhere yet (won't count in your totals)": "עדיין לא לשום קרן (לא ייכלל בסכומים)",
    "Units": "יחידות", "Got ₪": "התקבל ₪", "Paid ₪": "שולם ₪", "See the decision log": "ליומן ההחלטות",
    "First, today's balances": "קודם, היתרות של היום",
    "These funds have no units to price them, so their balance only changes when you type it. Leave one empty to keep it as it is.":
        "לקרנות האלה אין יחידות לתמחור, אז היתרה משתנה רק כשמקלידים אותה. שדה ריק משאיר את היתרה כמו שהיא.",
    "{amount} on {date}": "{amount} ב־{date}", "no balance yet": "אין עדיין יתרה", "Save and continue": "שמירה והמשך",
    "Skip": "דילוג", "How much can you put aside this month?": "כמה תוכלו לשים בצד החודש?", "Back": "חזרה",
    "Continue": "המשך", "Where should {amount} go?": "לאן ילכו {amount}?",
    "Suggested for your goals": "הצעה לפי היעדים שלכם",
    "All to long-term savings": "הכול לחיסכון לטווח ארוך", "Default": "ברירת מחדל", "default": "ברירת מחדל",
    "Keeps everything in the buy-only portfolio.": "הכול נשאר בתיק של קנייה בלבד.",
    "Set your own split": "חלוקה משלכם",
    "Hishtalmut and pension are funded automatically. Leave long-term blank and it gets whatever is not placed elsewhere.":
        "ההשתלמות והפנסיה מופקדות אוטומטית. טווח ארוך שנשאר ריק מקבל את כל מה שלא חולק למקום אחר.",
    "Notes for the decision log": "הערות ליומן ההחלטות", "Save this split": "שמירת החלוקה", "Right now:": "כרגע:",
    "Buy these this month": "מה לקנות החודש",
    "Approve {month}": "אישור {month}",
    "Either of you can approve. The month locks right away.": "מספיק אישור של אחד מכם. החודש ננעל מיד.",
    "Approve as {name}": "אישור בתור {name}",
    # A calculator plan
    "no tax event": "בלי אירוע מס", "Fund": "קרן", "Share now → after": "חלק עכשיו ← אחרי", "Sell": "מכירה",
    "Buy only": "קנייה בלבד", "Buy & sell": "קנייה ומכירה",
    "No trades: the amount is too small for the minimum trade size and fees.":
        "אין עסקאות: הסכום קטן מדי לגודל העסקה המינימלי ולעמלות.",
    "Nothing to invest, so nothing to buy.": "אין מה להשקיע, אז אין מה לקנות.",
    "Sold {amount}": "נמכר: {amount}", "Bought {amount}": "נקנה: {amount}", "fees {amount}": "עמלות: {amount}",
    "cash left {amount}.": "נשאר במזומן: {amount}.",
    "Still outside the ±{band}% band: {names}.": "עדיין מחוץ לטווח של ±{band}%: {names}.",
    "About 1 more deposit of this size would bring it back, without selling.":
        "בערך עוד הפקדה אחת בגודל הזה תחזיר לטווח, בלי למכור.",
    "About {n} more deposits of this size would bring it back, without selling.":
        "בערך עוד {n} הפקדות בגודל הזה יחזירו לטווח, בלי למכור.",
    "Deposits of this size alone won't bring it back within 10 years.":
        "הפקדות בגודל הזה לבדן לא יחזירו לטווח בתוך 10 שנים.",
    "Everything is within its band afterwards.": "אחרי זה הכול בתוך הטווח.",
    # Accounts
    "View accounts": "תצוגת חשבונות", "By goal": "לפי ייעוד", "By broker": "לפי גוף",
    "Saved. There's no price for that purchase date, so the gain counts from the day you entered the fund.":
        "נשמר. אין מחיר לתאריך הקנייה הזה, אז הרווח נספר מהיום שבו הקרן נוספה.",
    "No short-term, long-term, IRA or emergency accounts yet.": "עדיין אין חשבונות לטווח קצר, לטווח ארוך, IRA או חירום.",
    "Keren Hishtalmut and pension accounts are on the {page} page instead.": "קרנות השתלמות ופנסיה נמצאות בעמוד {page}.",
    "Recorded 1 purchase. Units and balances are updated.": "נרשמה קנייה אחת. היחידות והיתרות עודכנו.",
    "Recorded {n} purchases. Units and balances are updated.": "נרשמו {n} קניות. היחידות והיתרות עודכנו.",
    ", counting the funds held in units": ", לפי הקרנות שמוחזקות ביחידות",
    "Add a fund": "הוספת קרן", "Edit funds": "עריכת קרנות", "Funds in {group}": "הקרנות ב{group}",
    "on {amount} invested": "על {amount} שהושקעו", "On target": "ביעד", "+{n} pts over": "+{n} נק׳ מעל היעד", "−{n} pts under": "−{n} נק׳ מתחת ליעד", "Below": "מתחת ליעד", "Above": "מעל היעד",
    "Updated daily. Latest prices: {date}": "מתעדכן כל יום. המחירים האחרונים: {date}", "No daily price:": "אין מחיר יומי:",
    "Latest prices: {date}": "המחירים האחרונים: {date}",
    "No funds here yet. {add}.": "עדיין אין כאן קרנות. {add}.", "Add one": "להוספת קרן",
    "against what you put in": "ביחס למה שהופקד", "since you bought or entered each fund": "מאז שכל קרן נקנתה או נוספה",
    "We only ever suggest buying here, so you won't owe tax from this plan.": "כאן אנחנו מציעים רק לקנות, כך שהתוכנית הזו לא תחייב אתכם במס.",
    "Not taxed; rebalancing by selling is allowed.": "פטור ממס, ומותר לאזן גם במכירה.",
    "Set your monthly living costs in Settings to see how many months this covers.":
        "הגדירו את הוצאות המחיה החודשיות בהגדרות כדי לראות לכמה חודשים זה מספיק.",
    "1 fund.": "קרן אחת.", "1 fund is outside the ±{band}% band.": "קרן אחת מחוץ לטווח של ±{band}%.",
    # A bucket's funds, a fund's own page, a broker
    "Saved.": "נשמר.", "Save": "שמירה", "Target %": "יעד %", "Name": "שם", "not set": "לא הוגדר", "Not set": "לא הוגדר",
    "Enter the units you hold and the app works out the value from today's price. Tap a fund's name to change anything else, like the day you bought it.":
        "הזינו כמה יחידות יש לכם, והשווי יחושב לפי המחיר של היום. לשינוי כל דבר אחר, כמו יום הקנייה, הקישו על שם הקרן.",
    "{pct}% of the bucket now": "{pct}% מהייעוד עכשיו",
    "This fund has no market price, so its balance is typed on the Accounts page.": "לקרן הזו אין מחיר שוק, אז היתרה מוקלדת בעמוד החשבונות.",
    "{units} units × {price} now = {value}": "{units} יחידות × {price} עכשיו = {value}",
    "Add your units and the value will follow the price every day.": "הוסיפו את מספר היחידות, והשווי יתעדכן לפי המחיר בכל יום.",
    "Part of a multi-fund account; its details can't be edited here.": "הקרן היא חלק מחשבון עם כמה קרנות, ולכן אי אפשר לערוך כאן את הפרטים.",
    "Total of these funds": "סך הקרנות האלה", "Gain or loss {text}": "רווח או הפסד {text}",
    " (funds held in units)": " (קרנות שמוחזקות ביחידות)", "Targets add up to": "סכום היעדים",
    "Targets should add up to 100%.": "סכום היעדים צריך להיות 100%.",
    "← All accounts": "→ כל החשבונות", "Invested {amount} ·": "הושקעו {amount} ·",
    " on the funds held in units": " על הקרנות שמוחזקות ביחידות", "{institution} by fund": "{institution} לפי קרן",
    "No funds yet.": "עדיין אין קרנות.", "No funds yet. {add}.": "עדיין אין קרנות. {add}.", "Funds at {institution}": "הקרנות ב־{institution}", "Held at": "מוחזק ב־",
    "e.g. your bank or broker": "למשל הבנק או בית ההשקעות", "Change its units, date or target": "שינוי יחידות, תאריך או יעד",
    "New here? {link}": "קרן חדשה כאן? {link}", "Add a fund at {institution}": "הוספת קרן ב־{institution}",
    "Balance today": "היתרה היום", "Balance today in shekels": "היתרה היום בשקלים", "e.g. 50,000": "למשל 50,000",
    "Target": "יעד", "Target percent of the bucket": "יעד באחוזים מהייעוד", "% of the bucket": "% מהייעוד",
    "The other funds in this bucket add up to {n}%": "שאר הקרנות בייעוד הזה מגיעות ל־{n}%",
    ", so {n}% here completes it": ", אז {n}% כאן משלימים ל־100%",
    "Part of the {account} account": "חלק מהחשבון {account}", "{share}% of this bucket": "{share}% מהייעוד",
    "Price from {date}, updated daily": "מחיר מ־{date}, מתעדכן כל יום",
    "Saved. There's no price for that day, so profit or loss counts from the day you entered the fund.":
        "נשמר. אין מחיר ליום הזה, אז הרווח או ההפסד נספרים מהיום שבו הקרן נוספה.",
    "Bought on": "תאריך קנייה",
    "Profit or loss counts from this day's price. Empty counts from the day you entered the fund.":
        "הרווח או ההפסד נספרים מהמחיר של היום הזה. בלי תאריך, הספירה מתחילה מהיום שבו הקרן נוספה.",
    "Opened on": "תאריך פתיחה", "It can be withdrawn tax-free 6 years later.": "אפשר למשוך אותה בלי מס אחרי 6 שנים.",
    "Bucket": "ייעוד", "Remove this fund": "הסרת הקרן", "Bring this fund back": "החזרת הקרן",
    "It stops counting in your totals. Its history is kept, and you can bring it back.":
        "היא לא תיכלל יותר בסכומים. ההיסטוריה נשמרת, ואפשר להחזיר אותה.",
    "It counts in your totals again.": "היא תיכלל שוב בסכומים.", "Remove": "הסרה", "Bring back": "החזרה",
    # Adding funds
    "Add several": "הוספת כמה קרנות", "Add several funds": "הוספת כמה קרנות", "Just one": "רק אחת",
    "Fund number or ticker": "מספר קרן או טיקר", "e.g. 1183441 or VOO": "למשל 1183441 או VOO",
    "Fund name, number or ticker": "שם, מספר קרן או טיקר", "e.g. S&P 500, 1183441 or VOO": "למשל S&P 500, ‏1183441 או VOO",
    "Monthly deposit": "הפקדה חודשית", "Monthly deposit ₪": "הפקדה חודשית ₪",
    "Monthly deposit in shekels": "הפקדה חודשית בשקלים", "Monthly deposit (₪, optional)": "הפקדה חודשית (₪, לא חובה)",
    "The pension and Hishtalmut deposit totals here are each used only when no fund of that kind has its own monthly deposit.":
        "סכומי ההפקדה לפנסיה ולהשתלמות כאן משמשים רק כשלאף קרן מאותו סוג אין הפקדה חודשית משלה.",
    "No track data": "אין נתונים על המסלול",
    "Past returns: 12 months {a} · 3 years total {b} · 5 years total {c} · {month}": "תשואות עבר: 12 חודשים {a} · 3 שנים (סה״כ) {b} · 5 שנים (סה״כ) {c} · {month}",
    "Track returns: 12 months {a} · 3 years total {b} · 5 years total {c} · {month}": "תשואות המסלול: 12 חודשים {a} · 3 שנים (סה״כ) {b} · 5 שנים (סה״כ) {c} · {month}",
    "Past returns, from Pensia-Net / Gemel-Net, not a forecast": "תשואות עבר, מפנסיה-נט / גמל-נט, לא תחזית",
    "Company and track, or the fund number (optional)": "חברה ומסלול, או מספר הקופה (לא חובה)",
    "Leave it empty for a deposit or cash.": "השאירו ריק לפיקדון או למזומן.",
    "No number? Add a deposit or cash instead": "אין מספר? אפשר להוסיף פיקדון או מזומן",
    "e.g. Bank deposit": "למשל פיקדון בבנק", "e.g. 40": "למשל 40", "e.g. 30": "למשל 30", "Balance today ₪": "היתרה היום ₪",
    "optional": "לא חובה",
    "Profit or loss counts from this day's price. Leave it empty to count from today.":
        "הרווח או ההפסד נספרים מהמחיר של היום הזה. בלי תאריך, הספירה מתחילה מהיום.",
    "(it unlocks 6 years later)": "(נזילה אחרי 6 שנים)", "Add fund": "הוספת הקרן", "Price comes from": "המחיר מגיע מ",
    "Currency": "מטבע", "Exposure currency": "מטבע החשיפה", "Same as the fund": "כמו הקרן", "Market it tracks": "השוק שהקרן עוקבת אחריו",
    "Nothing (I type the balance)": "שום מקום (מקלידים את היתרה)", "TASE (Maya), daily price": "הבורסה (מאיה), מחיר יומי",
    "Ticker, daily price": "טיקר, מחיר יומי", "Gemel-Net, monthly return": "גמל־נט, תשואה חודשית",
    "Pensia-Net, monthly return": "פנסיה־נט, תשואה חודשית",
    "One fund per row: its TASE number or ticker, how many units you hold, the day you bought them and its target. Each number is looked up as you type. Empty rows are skipped.":
        "קרן אחת בכל שורה: מספר הקרן בבורסה או הטיקר, כמה יחידות יש לכם, יום הקנייה והיעד. כל מספר נבדק בזמן ההקלדה. שורות ריקות לא נכללות.",
    "Number or ticker": "מספר או טיקר", "Add another row": "שורה נוספת",
    "Targets should add up to 100% across the bucket's funds, including the ones you already have.":
        "סכום היעדים של כל הקרנות בייעוד, כולל הקיימות, צריך להיות 100%.",
    "Add these funds": "הוספת הקרנות",
    # Settings
    "Monthly living expenses (₪)": "הוצאות מחיה חודשיות (₪)", "Emergency fund: minimum months": "קרן חירום: מינימום חודשים",
    "Emergency fund: maximum months": "קרן חירום: מקסימום חודשים",
    "Voluntary Keren Hishtalmut deposit per month (₪, 0 if none)": "הפקדה חודשית וולונטרית לקרן השתלמות (₪, 0 אם אין)",
    "Priority rules for the suggested split: emergency fund to its minimum, then short-term goals, then long-term savings. The Hishtalmut deposit isn't part of the split; it counts in the retirement projection.":
        "כללי העדיפות לחלוקה המוצעת: קודם קרן החירום עד המינימום, אחר כך יעדים לטווח קצר, ואז חיסכון לטווח ארוך. ההפקדה להשתלמות לא חלק מהחלוקה, היא נספרת בתחזית הפרישה.",
    "Retirement projection": "תחזית פרישה", "Years until retirement": "שנים עד הפרישה",
    "Total monthly pension deposits, both of you (₪)": "סך ההפקדות החודשיות לפנסיה, של שניכם (₪)",
    "Conversion factor (balance ÷ factor = monthly pension; check your fund's report)": "מקדם המרה (יתרה ÷ מקדם = קצבה חודשית; מופיע בדוח של הקרן)",
    "Assumed inflation (%, used to turn a fund's historical return into a “real returns” rate)":
        "אינפלציה משוערת (%, להמרת התשואה ההיסטורית של קרן לתשואה ריאלית)",
    "Alerts": "התראות", "Alert when an estimate moves more than (%) in a day": "התראה כשהערכה זזה ביותר מ־(%) ביום",
    "After-tax net worth (estimate, not tax advice)": "שווי נקי אחרי מס (הערכה, לא ייעוץ מס)",
    "Capital gains tax rate (%)": "שיעור מס רווחי הון (%)", "Include מס יסף (surtax) on large gains": "לכלול מס יסף על רווחים גדולים",
    "מס יסף threshold per person, per year (₪)": "סף מס יסף לאדם, לשנה (₪)",
    "Alert when one market is above (% of all your money)": "התראה כששוק אחד עובר את (% מכל הכסף)",
    "Monthly living expenses": "הוצאות מחיה חודשיות", "Emergency fund, minimum months": "קרן חירום, מינימום חודשים",
    "Emergency fund, maximum months": "קרן חירום, מקסימום חודשים", "Keren Hishtalmut deposit": "הפקדה לקרן השתלמות",
    "Monthly pension deposits": "הפקדות חודשיות לפנסיה", "Conversion factor": "מקדם המרה", "Assumed inflation": "אינפלציה משוערת",
    "Alert when an estimate moves": "התראה על שינוי בהערכה", "Capital gains tax rate": "שיעור מס רווחי הון",
    "Surtax threshold": "סף מס יסף", "Other taxable income": "הכנסה חייבת אחרת",
    "Other taxable income of {name} in {year} (₪, for the surtax)": "הכנסה חייבת אחרת של {name} בשנת {year} (₪, לחישוב מס יסף)",
    "Can't estimate surtax: add other taxable income in Settings": "אי אפשר להעריך את מס יסף: הוסיפו הכנסה חייבת אחרת בהגדרות",
    "Tax rules last checked for {year}; they may have changed.": "כללי המס נבדקו לאחרונה עבור {year}, וייתכן שהשתנו.",
    "Alert when one market is above": "התראה על שוק אחד",
    "Nothing was saved.": "שום דבר לא נשמר.",
    "Emergency fund: the minimum months can't be above the maximum.": "קרן חירום: המינימום לא יכול להיות גבוה מהמקסימום.",
    # Calculator
    "What to buy": "מה לקנות",
    "New money goes to the funds furthest below target, in whole units.": "כסף חדש הולך לקרנות שהכי רחוקות מתחת ליעד, ביחידות שלמות.",
    "Try an amount": "לנסות סכום", "Portfolio": "תיק", "Amount to invest (₪, 0 to only rebalance)": "סכום להשקעה (₪, 0 רק לאיזון)",
    "Calculate": "חישוב",
    "You already recorded a plan for this amount in the last day. This is a new plan on top of it.":
        "כבר רשמתם תוכנית לסכום הזה ביממה האחרונה. זו תוכנית חדשה נוספת.",
    "Record these purchases as done": "רישום הקניות האלה כבוצעו",
    "Record these purchases again, as another purchase": "רישום הקניות האלה שוב, כקנייה נוספת",
    "Record “{plan}” as done": "רישום „{plan}” כבוצע", "Record “{plan}” again, as another purchase": "רישום „{plan}” שוב, כקנייה נוספת",
    "Value": "שווי", "Now vs target": "עכשיו מול היעד", "Unit price": "מחיר ליחידה",
    "{now}% now, target {target}%": "{now}% עכשיו, יעד {target}%", "Targets add up to {n}%": "סכום היעדים {n}%",
    "; they should add up to 100%": "; צריך להגיע ל־100%", "Edit targets": "עריכת יעדים", "Rules": "כללים",
    "Balanced when within ± (% of the target)": "מאוזן בטווח של ± (% מהיעד)",
    "With 10, a fund with a 30% target counts as balanced anywhere from 27% to 33%.": "עם 10, קרן עם יעד של 30% נחשבת מאוזנת בכל מקום בין 27% ל־33%.",
    "Fee per trade (₪)": "עמלה לעסקה (₪)", "Skip trades smaller than (₪)": "לדלג על עסקאות קטנות מ־(₪)",
    "Always leave in the account (₪)": "להשאיר תמיד בחשבון (₪)", "Save rules": "שמירת הכללים",
    "Please enter an amount in shekels.": "נא להזין סכום בשקלים.", "Please enter numbers.": "נא להזין מספרים.",
    "Unknown portfolio.": "תיק לא מוכר.", "That plan can't be recorded.": "אי אפשר לרשום את התוכנית הזו.",
    # Goals
    "The emergency fund target comes from Settings (months of living expenses), so it needs no goal here.":
        "היעד של קרן החירום מגיע מההגדרות (חודשי הוצאות מחיה), אז אין צורך ביעד כאן.",
    "Goal planner": "תכנון יעדים",
    "Each bucket's balance counts toward its goals, earliest date first and past dates last. “Needed” is the monthly amount that reaches the goal on time.":
        "היתרה של כל ייעוד נספרת לטובת היעדים שלו, מהתאריך המוקדם ביותר, ותאריכים שעברו בסוף. „נדרש” הוא הסכום החודשי שמגיע ליעד בזמן.",
    "Goal": "יעד", "Saved": "נחסך", "Needed / month": "נדרש בחודש", "Status": "מצב", "no amount yet": "עדיין אין סכום",
    "by {date}": "עד {date}", "{pct}% saved": "{pct}% נחסך", "{n} months": "{n} חודשים",
    "On track": "בקצב", "Behind": "בפיגור", "No date": "בלי תאריך", "Starting": "בהתחלה", "No amount": "בלי סכום",
    "{bucket}: you've been saving {amount} a month (average of your last approved months).": "{bucket}: חסכתם {amount} בחודש (ממוצע החודשים האחרונים שאושרו).",
    "Early retirement": "פרישה מוקדמת", "Monthly income you'll need (₪)": "ההכנסה החודשית שתצטרכו (₪)", "e.g. 15,000": "למשל 15,000",
    "Set as my goal": "שמירה כיעד", "Only calculate": "רק לחשב", "You need": "צריך", "{amount} a month × 300": "{amount} בחודש × 300",
    "You have now, with the IRA": "יש לכם עכשיו, כולל ה־IRA", "That would pay today": "זה ישלם היום", "{amount} a month": "{amount} בחודש",
    "Still to go": "נשאר", "You've been saving {amount} a month": "חסכתם {amount} בחודש", "You're there": "הגעתם", "No pace yet": "אין עדיין קצב",
    "Saved as your {name} goal.": "נשמר כיעד {name}.", "Your {name} goal is still {amount}.": "היעד {name} עדיין {amount}.",
    "Your {name} goal has no amount yet.": "ליעד {name} עדיין אין סכום.", "Not saved as a goal yet.": "עדיין לא נשמר כיעד.",
    "The rule of 300: save 300 months of income and take out 4% a year. In today's shekels and before tax; the time assumes 4% growth a year after inflation. Pension isn't counted.":
        "כלל ה־300: חוסכים 300 חודשי הכנסה ומושכים 4% בשנה. בשקלים של היום ולפני מס; הזמן מניח צמיחה של 4% בשנה אחרי אינפלציה. הפנסיה לא נספרת.",
    "archived": "בארכיון", "New car": "רכב חדש", "Target (₪)": "יעד (₪)", "Target date": "תאריך יעד", "Active": "פעיל",
    "Archived": "בארכיון", "Add goal": "הוספת יעד",
    "Type the monthly income in shekels, like 15,000.": "הקלידו את ההכנסה החודשית בשקלים, למשל 15,000.",
    "Target: type an amount such as 80,000.": "יעד: הקלידו סכום כמו 80,000.",
    # Logs
    "Your first approved month will show up here, with who approved it and where the money went.": "החודש המאושר הראשון שלכם יופיע כאן, עם מי שאישר ולאן הלך הכסף.",
    "Saved {amount} · approved by {names} on {date}": "נחסכו {amount} · אישרו {names} ב־{date}",
    "Upcoming:": "צפוי:", "Expenses:": "הוצאות:", "Goals:": "יעדים:", "Notes:": "הערות:",
    "{done} of {total} transfers done": "בוצעו {done} מתוך {total} העברות",
    "Every sign-in and change, newest first. This log cannot be edited.": "כל כניסה וכל שינוי, מהחדש לישן. אי אפשר לערוך את היומן.",
    "When (UTC)": "מתי (UTC)", "Who": "מי", "What": "מה", "Detail": "פרטים",
    # Returns
    "Our actual money-weighted annual return per portfolio, compared with the S&P 500 as if the same deposits had bought it instead. An estimate from the deposits and balances on file.":
        "התשואה השנתית בפועל של כל תיק, משוקללת לפי ההפקדות, לעומת S&P 500 כאילו אותן הפקדות היו קונות אותו. הערכה לפי ההפקדות והיתרות שנרשמו.",
    "We'll show your real return 3 months after your first approved deposit.": "נציג את התשואה האמיתית שלכם 3 חודשים אחרי ההפקדה המאושרת הראשונה.",
    "{portfolio}, ours and the S&P 500": "{portfolio}, שלנו ו־S&P 500", "Period": "תקופה", "Us": "אנחנו", "Difference": "הפרש",
    "Since start": "מההתחלה", "Last 12 months": "12 החודשים האחרונים", "Pension & Keren Hishtalmut": "פנסיה וקרן השתלמות",
    "Deposits are payroll-automatic with no logged amounts, so this is each fund's own published return, not a money-weighted figure of ours.":
        "ההפקדות יורדות אוטומטית מהמשכורת בלי סכומים רשומים, אז זו התשואה שכל קרן מפרסמת, ולא חישוב משוקלל שלנו.",
    "Not enough history yet": "עדיין אין מספיק היסטוריה",
    # Net worth
    "Net worth over time": "השווי הנקי לאורך זמן", "The chart starts on the second day with data.": "הגרף מתחיל ביום השני שיש בו נתונים.",
    "Savings, all five buckets": "חיסכון, כל חמשת הייעודים", "owed": "חוב", "After tax, without pension": "אחרי מס, בלי פנסיה",
    "(estimate, not tax advice)": "(הערכה, לא ייעוץ מס)", "After-tax net worth (estimate)": "שווי נקי אחרי מס (הערכה)",
    "Pension ({amount}) is excluded above - it's paid as an annuity and taxed differently, not as a lump sum. IRA is never taxed. Keren Hishtalmut is counted as tax-free (see each fund's note below). Dividends aren't estimated here: accumulating funds pay none, and distributing funds already have tax withheld at source.":
        "הפנסיה ({amount}) לא נכללת למעלה: היא משולמת כקצבה וממוסה אחרת, לא כסכום חד־פעמי. IRA לא ממוסה אף פעם. קרן השתלמות נספרת כפטורה ממס (ראו את ההערה של כל קרן למטה). דיבידנדים לא מוערכים כאן: קרנות צוברות לא מחלקות, ובקרנות מחלקות המס כבר נוכה במקור.",
    "Cost": "עלות", "Method": "שיטה", "Gain/loss": "רווח/הפסד", "Taxable gain / loss": "רווח / הפסד לצורכי מס",
    "After tax (alone)": "אחרי מס (בנפרד)", "Shekel (CPI)": "שקל (מדד)", "Foreign currency": "מטבע חוץ",
    "Gains and losses offset each other across emergency, short-term and long-term funds (as if sold the same year): total taxable gain {gain}, total deductible loss {loss}":
        "רווחים והפסדים מתקזזים בין קרנות החירום, הטווח הקצר והטווח הארוך (כאילו נמכרו באותה שנה): סך הרווח החייב {gain}, סך ההפסד המותר בקיזוז {loss}",
    ", leaving {amount} loss you could carry forward": ", ונשאר הפסד של {amount} להעברה לשנים הבאות",
    "Tax at {rate}%: {amount}": "מס של {rate}%: {amount}", "+ {amount} מס יסף surtax": "+ {amount} מס יסף", "= {amount} total.": "= {amount} בסך הכול.",
    "Your gain for the year is above the מס יסף threshold - selling over more than one year would avoid some of the surtax.":
        "הרווח השנתי שלכם מעל סף מס יסף: מכירה על פני יותר משנה אחת תחסוך חלק ממנו.",
    "Not counted in the tax total above: {names}. Each one's row says why; you can change a fund on {accounts}.":
        "לא נכללות בסך המס למעלה: {names}. בשורה של כל אחת כתוב למה, ואפשר לשנות קרן בעמוד {accounts}.",
    "Suggested from the fund's tax annex: {index}": "הצעה לפי נספח המס של הקרן: {index}",
    "Surtax isn't estimated for {names}.": "מס יסף לא מוערך עבור {names}.",
    "How this is calculated": "איך זה מחושב",
    "This is an estimate for planning, not tax advice. Shekel-denominated funds (Israeli mutual funds, keren kaspit, Israeli ETFs) use the CPI-linked method: the taxable gain is the nominal gain minus the inflationary part of the cost (so inflation never gets taxed as if it were real profit) - and inflation never turns a loss into something smaller, or a gain into a loss. Foreign-currency securities (US stocks and ETFs on a foreign exchange) measure the gain two ways - as if held in that currency, and as the actual shekel result - and always use whichever is smaller, so a currency move alone is never taxed as if it were a profit. Capital gains tax is {rate}% (Settings), due only if sold; this page shows what you'd owe if everything taxable were sold today. מס יסף (an extra 3% on income above the threshold, plus 2% on large gains) is optional and off by default; when on, the threshold is per person per year, and a joint fund's gain is split in half.":
        "זו הערכה לתכנון, לא ייעוץ מס. קרנות שקליות (קרנות נאמנות, קרנות כספיות, קרנות סל ישראליות) מחושבות בשיטת ההצמדה למדד: הרווח החייב הוא הרווח הנומינלי פחות החלק האינפלציוני של העלות, כך שאינפלציה לא ממוסה כאילו הייתה רווח אמיתי, והיא גם לא מקטינה הפסד ולא הופכת רווח להפסד. בניירות ערך במטבע חוץ (מניות וקרנות סל בבורסה בחו״ל) הרווח נמדד בשתי דרכים, במטבע עצמו ובתוצאה בשקלים, ותמיד לוקחים את הקטן מביניהם, כך ששינוי בשער לבדו לא ממוסה כרווח. מס רווחי הון הוא {rate}% (בהגדרות), ומשולם רק במכירה; העמוד הזה מראה כמה תשלמו אם כל מה שחייב במס יימכר היום. מס יסף (3% נוספים על הכנסה מעל הסף, ועוד 2% על רווחים גדולים) הוא אופציונלי וכבוי כברירת מחדל; כשהוא פעיל, הסף הוא לאדם לשנה, ורווח בקרן משותפת מתחלק לשניים.",
    "Update {name}": "עדכון {name}", "Value today (₪)": "השווי היום (₪)", "Add an asset or debt": "הוספת נכס או חוב",
    "For example the apartment's value, a car, or the mortgage balance. Old values are kept as history.":
        "למשל שווי הדירה, רכב או יתרת המשכנתא. ערכים קודמים נשמרים בהיסטוריה.",
    "Apartment": "דירה", "Type": "סוג", "Asset": "נכס", "Debt (mortgage, loan)": "חוב (משכנתא, הלוואה)", "Add": "הוספה",
    "Add the purchase date to include this in the tax estimate.": "הוסיפו את תאריך הקנייה כדי לכלול את הקרן בהערכת המס.",
    "CPI unavailable - showing the nominal gain, not inflation-adjusted.": "אין נתוני מדד: מוצג הרווח הנומינלי, בלי התאמה לאינפלציה.",
    "Tax index": "בסיס ההצמדה", "Tax annex": "נספח המס", "CPI": "מדד", "USD": "דולר", "EUR": "אירו", "GBP": "ליש״ט",
    "The fund's tax annex says: {index} (checked {date}).": "לפי נספח המס של הקרן: {index} (נבדק ב־{date}).",
    "Is the tax index CPI or a currency? Look for בסיס ההצמדה in the fund's tax annex on Maya.": "בסיס ההצמדה הוא המדד או מטבע? חפשו ״בסיס ההצמדה״ בנספח המס של הקרן במאיה.",
    "tax currency missing": "חסר מטבע לחישוב המס",
    "rate missing": "חסר שער", "IRA - never taxed.": "IRA: לא ממוסה אף פעם.", "Tax-free - 6 years have passed.": "פטור ממס: עברו 6 שנים.",
    "Would owe nothing if withdrawn now.": "לא יהיה מס במשיכה עכשיו.",
    "Value: type an amount such as 1,250,000.": "שווי: הקלידו סכום כמו 1,250,000.", "Name and type are required.": "צריך שם וסוג.",
    # Tracks
    "Investment tracks": "מסלולי השקעה",
    "Every account side by side. A Hishtalmut S&P 500 track and an S&P 500 ETF can differ in fees, currency hedging, cash held and tax, so each uses its own published returns.":
        "כל החשבונות זה לצד זה. מסלול S&P 500 בהשתלמות וקרן סל על S&P 500 יכולים להיות שונים בדמי ניהול, בגידור מטבע, במזומן ובמס, אז לכל אחד התשואות שהוא מפרסם.",
    "Account": "חשבון", "Share": "חלק", "Last month": "החודש שעבר", "12 months": "12 חודשים",
    # Exposure
    "What your money is invested in, not who manages it: an S&P 500 fund from an Israeli company counts as US. Pick one or more ways to split it.":
        "במה הכסף מושקע, לא מי מנהל אותו: קרן S&P 500 של חברה ישראלית נספרת כארה״ב. בחרו דרך אחת או יותר לחלק אותו.",
    "Split by": "חלוקה לפי", "Include pension and Hishtalmut": "לכלול פנסיה והשתלמות", "With pension & Hishtalmut": "כולל פנסיה והשתלמות",
    "Without": "בלי", "No pension or Keren Hishtalmut money is entered yet, so it isn't part of this.": "עדיין לא הוזן כסף בפנסיה או בקרן השתלמות, אז הוא לא חלק מזה.",
    "By {what}": "לפי {what}", "Exposure by {what}": "חשיפה לפי {what}", "Show all {n}": "להציג את כל {n}",
    "What each fund is counted as": "איך כל קרן נספרת",
    "The splits are estimates from the index a fund follows. Tap a fund if it's wrong or gray.": "החלוקות הן הערכה לפי המדד שהקרן עוקבת אחריו. אם משהו שגוי או אפור, הקישו על הקרן.",
    "weights from {date} ({source})": "משקלות מ־{date} ({source})", "moves {n}× its index, counted here at face value": "זזה פי {n} מהמדד, ונספרת כאן לפי השווי",
    "Not known yet, shown in gray": "עדיין לא ידוע, מוצג באפור", "What it holds": "מה היא מחזיקה", "Recognise it from the name": "לזהות לפי השם",
    "Country": "מדינה", "Region": "אזור", "Sector": "ענף", "Asset type": "סוג נכס", "Market": "שוק",
    "Communication": "תקשורת", "Consumer discretionary": "צריכה מחזורית", "Consumer staples": "צריכה בסיסית", "Energy": "אנרגיה",
    "Financials": "פיננסים", "Health care": "בריאות", "Industrials": "תעשייה", "Materials": "חומרי גלם", "Not stocks": "לא מניות",
    "Real estate": "נדל״ן", "Technology": "טכנולוגיה", "Utilities": "תשתיות", "Stocks": "מניות", "No country": "בלי מדינה",
    "Gold and crypto": "זהב וקריפטו", "US dollar": "דולר אמריקאי", "Shekel": "שקל", "Euro": "אירו",
    "Pound": "לירה שטרלינג", "Yen": "ין", "Swiss franc": "פרנק שווייצרי", "Canadian dollar": "דולר קנדי", "Taiwan dollar": "דולר טייוואני",
    "Yuan": "יואן", "Won": "וון", "Rupee": "רופי", "Australian dollar": "דולר אוסטרלי", "Other currencies": "מטבעות אחרים",
    "State Street factsheet": "דף הקרן של State Street",
    "ChartRow and ETF Research Center, from QQQ's holdings": "ChartRow ו־ETF Research Center, לפי ההחזקות של QQQ",
    "ETF Research Center, from SOXQ's holdings": "ETF Research Center, לפי ההחזקות של SOXQ",
    "North America": "צפון אמריקה", "Asia-Pacific": "אסיה והפסיפיק", "Latin America": "אמריקה הלטינית", "Middle East and Africa": "המזרח התיכון ואפריקה",
    "Australia": "אוסטרליה", "Austria": "אוסטריה", "Belgium": "בלגיה", "Brazil": "ברזיל", "Canada": "קנדה", "Chile": "צ׳ילה", "China": "סין",
    "Colombia": "קולומביה", "Czechia": "צ׳כיה", "Denmark": "דנמרק", "Finland": "פינלנד", "France": "צרפת", "Germany": "גרמניה", "Greece": "יוון",
    "Hong Kong": "הונג קונג", "Hungary": "הונגריה", "India": "הודו", "Indonesia": "אינדונזיה", "Ireland": "אירלנד", "Italy": "איטליה",
    "Japan": "יפן", "Kuwait": "כווית", "Malaysia": "מלזיה", "Mexico": "מקסיקו", "Netherlands": "הולנד", "New Zealand": "ניו זילנד",
    "Norway": "נורווגיה", "Peru": "פרו", "Philippines": "הפיליפינים", "Poland": "פולין", "Portugal": "פורטוגל", "Qatar": "קטאר",
    "Saudi Arabia": "ערב הסעודית", "Singapore": "סינגפור", "South Africa": "דרום אפריקה", "South Korea": "דרום קוריאה", "Spain": "ספרד",
    "Sweden": "שוודיה", "Switzerland": "שווייץ", "Taiwan": "טייוואן", "Thailand": "תאילנד", "Turkey": "טורקיה",
    "United Arab Emirates": "איחוד האמירויות", "United Kingdom": "בריטניה", "United States": "ארה״ב",
    "One US technology company": "חברת טכנולוגיה אמריקאית אחת", "One Taiwanese technology company": "חברת טכנולוגיה טייוואנית אחת",
    "Israeli stocks": "מניות ישראליות", "Stocks, countries and sectors unknown": "מניות, מדינות וענפים לא ידועים",
    "Israeli money market (Israeli deposits and short bonds)": "קרן כספית ישראלית (פיקדונות ואג״ח קצר בישראל)",
    "Israeli bonds": "אג״ח ישראלי", "Bonds, country unknown": "אג״ח, מדינה לא ידועה",
    "MSCI ACWI (world with emerging markets)": "MSCI ACWI (העולם כולל שווקים מתעוררים)",
    "MSCI ACWI IMI (world, all company sizes)": "MSCI ACWI IMI (העולם, חברות בכל הגדלים)",
    # Pension
    "Pension and Hishtalmut": "פנסיה והשתלמות", "Pension and Keren Hishtalmut": "פנסיה וקרן השתלמות",
    "Pension + Keren Hishtalmut": "פנסיה + קרן השתלמות", "Pension {pension} · Hishtalmut {hishtalmut}": "פנסיה {pension} · השתלמות {hishtalmut}",
    "includes estimates": "כולל הערכות",
    "Funds": "קרנות", "Withdrawable": "נזילה", "Withdrawable tax-free from {date}, in {duration}": "נזילה בלי מס מ־{date}, בעוד {duration}",
    "set the opening date": "הגדירו את תאריך הפתיחה", "{link} to see when it unlocks": "{link} כדי לראות מתי היא נזילה",
    "Estimate": "הערכה", ", typed {date}": ", הוקלד ב־{date}", "Typed {date}": "הוקלד ב־{date}", "No balance yet": "אין עדיין יתרה",
    "No pension or Keren Hishtalmut funds yet. {add} by its Gemel-Net or Pensia-Net number.":
        "עדיין אין קרנות פנסיה או השתלמות. {add} לפי המספר שלה בגמל־נט או בפנסיה־נט.",
    "Pension and Hishtalmut balance today {balance}, deposits {monthly} a month, {years} years to retirement, conversion factor {factor}. In today's shekels, before tax. Change these in {settings}.":
        "יתרת הפנסיה וההשתלמות היום {balance}, הפקדות של {monthly} בחודש, {years} שנים עד הפרישה, מקדם המרה {factor}. בשקלים של היום, לפני מס. אפשר לשנות את זה ב{settings}.",
    "Expected starts from {rate}% a year after inflation and moves toward your pension fund's own record. The record is {years} years long, so it counts for that much out of {full}: a few good or bad years say little about the long run. Cautious and Strong are 2 points below and above.":
        "התרחיש הצפוי מתחיל מ־{rate}% בשנה אחרי אינפלציה, ומתקרב לביצועים של קרן הפנסיה שלכם. יש לה היסטוריה של {years} שנים, אז היא נספרת במשקל הזה מתוך {full}: כמה שנים טובות או רעות לא אומרות הרבה על הטווח הארוך. התרחישים הזהיר והחזק נמוכים וגבוהים ב־2 נקודות.",
    "Your pension fund has no price history yet, so these are assumed rates, not based on its own track record.":
        "לקרן הפנסיה עדיין אין היסטוריית מחירים, אז אלה שיעורים משוערים ולא לפי הביצועים שלה.",
    "The chart appears once you have a pension balance or monthly deposits, and the years to retirement are set.":
        "הגרף יופיע כשתהיה יתרת פנסיה או הפקדות חודשיות, ומספר השנים עד הפרישה יוגדר.",
    "Scenario": "תרחיש", "Real return": "תשואה ריאלית", "Balance at retirement": "היתרה בפרישה", "A month in retirement": "בחודש בפרישה",
    "Cautious": "זהיר", "Expected": "צפוי", "Strong": "חזק",
    "Adding ₪500 a month adds about {amount} to the monthly pension in the expected scenario.":
        "הוספה של 500 ₪ בחודש מוסיפה בערך {amount} לקצבה החודשית בתרחיש הצפוי.",
    "The Expected scenario comes to about {amount}/month: {pension} from pension and Hishtalmut (balance ÷ {factor}) and {savings} from savings at a 4% withdrawal rate (the Trinity Study's long-run benchmark). That is {pct}% of your current {expenses}/month expenses.":
        "התרחיש הצפוי מגיע לבערך {amount} בחודש: {pension} מפנסיה והשתלמות (יתרה ÷ {factor}) ו־{savings} מחסכונות במשיכה של 4% בשנה (הסטנדרט לטווח ארוך של מחקר טריניטי). זה {pct}% מההוצאות הנוכחיות שלכם, {expenses} בחודש.",
    "Try different assumptions - this never changes your saved Settings. Pension and Hishtalmut balance {pension}, long-term + IRA savings {savings}, today.":
        "נסו הנחות אחרות; זה לא משנה את ההגדרות השמורות. יתרת הפנסיה וההשתלמות {pension}, חיסכון לטווח ארוך ו־IRA {savings}, נכון להיום.",
    "Years to retirement:": "שנים עד הפרישה:", "Try saving {amount} a month (long-term + IRA)": "נסו לחסוך {amount} בחודש (לטווח ארוך ו־IRA)",
    "Monthly pension + Hishtalmut deposits:": "הפקדות חודשיות לפנסיה והשתלמות:", "Growth after inflation:": "צמיחה מעל האינפלציה:",
    "Recalculate": "חישוב מחדש", "Reset to our plan": "חזרה לתוכנית שלנו", "What you'd have at retirement (in today's shekels):": "כמה יהיה לכם בפרישה (בשקלים של היום):",
    "About {total} a month in retirement (today's shekels, before tax)": "בערך {total} בחודש בפרישה (בשקלים של היום, לפני מס)",
    "{pension} from pension and Hishtalmut · {savings} from savings": "{pension} מפנסיה והשתלמות · {savings} מהחסכונות",
    "(pension and Hishtalmut ÷ {factor}, plus {rate}% a year of savings)": "(פנסיה והשתלמות ÷ {factor}, ועוד {rate}% בשנה מהחסכונות)",
    "{rate}% a year after inflation · today's shekels · before tax": "{rate}% בשנה אחרי אינפלציה · בשקלים של היום · לפני מס",
    "less than your current plan ({amount}).": "פחות מהתוכנית הנוכחית ({amount}).", "a year": "בשנה", "A passkey signs you in with your face, fingerprint or device PIN instead of a password.": "מפתח גישה מכניס אתכם עם זיהוי פנים, טביעת אצבע או קוד המכשיר, במקום סיסמה.", "New here? See the first-time steps.": "פעם ראשונה כאן? ראו את צעדי ההתחלה.", "more than your current plan ({amount}).": "יותר מהתוכנית הנוכחית ({amount}).",
    # Year-end
    "{year} year-end": "סיכום {year}", "{year} year-end summary": "סיכום שנת {year}", "← {year}": "→ {year}", "{year} →": "{year} ←",
    "No activity recorded for {year} - nothing to summarize yet.": "לא נרשמה פעילות ב־{year}, אז עדיין אין מה לסכם.",
    "Saved this year": "נחסך השנה", "Saved each month:": "נחסך בכל חודש:", "Savings rate": "שיעור החיסכון",
    "Net income for {year} (₪, optional)": "הכנסה נטו ב־{year} (₪, לא חובה)", "Savings rate: {rate} of income.": "שיעור החיסכון: {rate} מההכנסה.",
    "Set your net income above to see a savings rate.": "הזינו למעלה את ההכנסה נטו כדי לראות את שיעור החיסכון.",
    "Start of {year}": "תחילת {year}", "End of {year}": "סוף {year}", "Before tax": "לפני מס", "(estimate)": "(הערכה)", "Change:": "שינוי:",
    "After-tax figures apply today's overall effective tax rate to each date's savings - not a full historical reconstruction (that would need that date's own CPI/exchange rates and cost basis).":
        "הסכומים אחרי מס מחילים את שיעור המס האפקטיבי של היום על החיסכון בכל תאריך. זה לא שחזור היסטורי מלא, שהיה דורש את המדד, שערי המטבע והעלות של אותו תאריך.",
    "Returns in {year}": "תשואות ב־{year}", "Full breakdown on {page}.": "הפירוט המלא בעמוד {page}.",
    "Exposure at year end": "החשיפה בסוף השנה",
    "Today's tags and values (not reconstructed for {year} specifically - see {page}).": "הסיווגים והשווי של היום (לא משוחזרים ל־{year} עצמה; ראו {page}).",
    "Today's state (no historical goal-progress log is kept).": "המצב של היום (לא נשמרת היסטוריה של התקדמות היעדים).",
    "Decisions in {year}": "החלטות ב־{year}", "No approved months in {year}.": "אין חודשים מאושרים ב־{year}.",
    "{month} - saved {amount}": "{month}: נחסכו {amount}", "Tax-filing checklist (Form 135)": "רשימה לדוח השנתי (טופס 135)",
    "A reminder list, not tax advice.": "רשימת תזכורות, לא ייעוץ מס.",
    "Self-deposits to pension (sections 45A/47)": "הפקדות עצמאיות לפנסיה (סעיפים 45א/47)",
    "Donations (section 46) - keep the receipts": "תרומות (סעיף 46); לשמור את הקבלות", "Life insurance premiums": "פרמיות לביטוח חיים",
    "Keren Hishtalmut deposits above the employer's": "הפקדות לקרן השתלמות מעבר לחלק המעסיק", "Children's credit points": "נקודות זיכוי לילדים",
    "Academic degree credit points": "נקודות זיכוי לתואר אקדמי",
    "Capital gains/losses to offset from foreign brokers (Form 867 from Israeli brokers)": "רווחים והפסדי הון לקיזוז מברוקרים בחו״ל (טופס 867 מברוקרים בישראל)",
    "Download the annual reports from your pension and savings funds": "להוריד את הדוחות השנתיים מקרנות הפנסיה והחיסכון",
    "Income: type an amount such as 250,000.": "הכנסה: הקלידו סכום כמו 250,000.",
    # First-time setup
    "Set up": "הגדרה ראשונית", "Step {n} of {total}": "שלב {n} מתוך {total}", "Ups and downs": "עליות וירידות", "Your split": "החלוקה שלכם",
    "Let's set up your savings": "בואו נגדיר את החיסכון",
    "Five short steps: your goals, how you feel about ups and downs, your split, your accounts and your funds.":
        "חמישה שלבים קצרים: היעדים, היחס שלכם לעליות וירידות, החלוקה, החשבונות והקרנות.",
    "You can skip any step and change every answer later. Setup never moves any money.":
        "אפשר לדלג על כל שלב ולשנות כל תשובה אחר כך. ההגדרה אף פעם לא מזיזה כסף.",
    "Already added from your broker file": "כבר נוספו מקובץ בית ההשקעות",
    "Continue setup": "להמשיך בהגדרה", "Start": "להתחיל", "Skip setup, I'll add things myself": "לדלג על ההגדרה ולהוסיף לבד",
    "What are you saving for?": "בשביל מה אתם חוסכים?",
    "Most people save for several things at once, so pick as many as you like. Amounts and years are optional.":
        "רוב האנשים חוסכים לכמה דברים במקביל, אז אפשר לבחור כמה שרוצים. סכומים ושנים הם לא חובה.",
    "For surprises. A few months of expenses, easy to reach.": "להפתעות. כמה חודשי הוצאות, בהישג יד.",
    "Save for emergencies": "חיסכון לחירום", "Your monthly expenses (₪)": "ההוצאות החודשיות שלכם (₪)", "Not sure yet": "עוד לא בטוחים",
    "Short term": "טווח קצר", "Things you plan to pay for in the next few years.": "דברים שאתם מתכננים לשלם עליהם בשנים הקרובות.",
    "Car": "רכב", "Vacation": "חופשה", "Wedding": "חתונה", "Home down payment": "הון עצמי לדירה", "Something else": "משהו אחר",
    "Long term": "טווח ארוך", "Money you can leave alone for many years.": "כסף שאפשר לא לגעת בו הרבה שנים.",
    "Children's education": "לימודים לילדים", "Financial independence": "עצמאות כלכלית",
    "What is it for?": "בשביל מה?", "Amount (₪)": "סכום (₪)", "By year": "עד שנה",
    "In a bad year, how big a drop could you sit through?": "בשנה רעה, איזו ירידה תוכלו לשאת בלי למכור?",
    "Think of ₪100,000 in long-term savings. Your answer is shown next to your split. It doesn't choose a split for you. Leave it empty to skip.":
        "חשבו על 100,000 ₪ בחיסכון לטווח ארוך. התשובה תוצג ליד החלוקה שלכם, אבל היא לא בוחרת חלוקה בשבילכם. אפשר להשאיר ריק ולדלג.",
    "Up to {n}%": "עד {n}%", "₪100,000 becomes {amount}": "100,000 ₪ הופכים ל־{amount}",
    "How do you want to split your long-term savings?": "איך לחלק את החיסכון לטווח ארוך?",
    "Your own target for stocks, bonds and cash, adding up to 100%. Your emergency fund and short-term goals stay separate. Leave it empty to skip.":
        "יעד משלכם למניות, אג״ח ומזומן, שמסתכם ב־100%. קרן החירום והיעדים לטווח קצר נשארים בנפרד. אפשר להשאיר ריק ולדלג.",
    "Less {what}": "פחות {what}", "More {what}": "יותר {what}", "Adds up to 100%": "מסתכם ב־100%",
    "In an example bad year, about {pct}% down": "בשנה רעה לדוגמה, ירידה של בערך {pct}%",
    "You said you could sit through a drop of up to {n}%.": "אמרתם שתוכלו לשאת ירידה של עד {n}%.",
    "The example has stocks down {stocks}%, bonds down {bonds}% and cash unchanged. It is not a forecast, and real years can be worse.":
        "בדוגמה המניות יורדות ב־{stocks}%, האג״ח ב־{bonds}% והמזומן לא משתנה. זו לא תחזית, ושנים אמיתיות יכולות להיות גרועות יותר.",
    "Which accounts do you have?": "אילו חשבונות יש לכם?",
    "We never ask for a bank or broker password. Balances are optional; you can type them in your first monthly session.":
        "אנחנו אף פעם לא מבקשים סיסמה לבנק או לבית השקעות. יתרות הן לא חובה, ואפשר להקליד אותן בפגישה החודשית הראשונה.",
    "Bank savings": "חיסכון בבנק", "Deposits and savings accounts": "פיקדונות וחשבונות חיסכון", "Investment account": "חשבון השקעות",
    "At a bank or a broker. You add its funds in the next step.": "בבנק או בבית השקעות. את הקרנות מוסיפים בשלב הבא.",
    "Self-managed IRA": "IRA בניהול עצמי", "You choose the funds yourself. You add them in the next step.": "אתם בוחרים את הקרנות. מוסיפים אותן בשלב הבא.",
    "Study fund, usually through work": "בדרך כלל דרך העבודה", "Your pension fund": "קרן הפנסיה שלכם",
    "Balance today (₪)": "היתרה היום (₪)", "Later": "אחר כך", "Counts toward": "נספר לטובת",
    "Add the funds you already hold": "הוסיפו את הקרנות שכבר יש לכם",
    "Each fund's target starts as its type's share of your split, divided equally between funds of that type. You can change targets later on Edit funds.":
        "היעד של כל קרן מתחיל מהחלק של הסוג שלה בחלוקה, שמתחלק שווה בין הקרנות מאותו סוג. אפשר לשנות יעדים אחר כך בעריכת הקרנות.",
    "{n}% of your split": "{n}% מהחלוקה שלכם", "{n} units": "{n} יחידות", "target {n}%": "יעד {n}%",
    "not found yet, so it's kept under this number": "עדיין לא נמצאה, אז היא נשמרת תחת המספר הזה", "Remove {name}": "הסרת {name}",
    "Held in": "מוחזקת ב־", "Skip for now": "לדלג בינתיים", "Check your setup": "בדיקת ההגדרה",
    "Nothing is saved to your accounts until you finish. You can change it all later.": "שום דבר לא נשמר עד הסיום. אפשר לשנות הכול אחר כך.",
    "Finish setup": "סיום ההגדרה", "Short-term goals": "יעדים לטווח קצר", "Long-term goals": "יעדים לטווח ארוך",
    "Drop you could sit through": "ירידה שתוכלו לשאת", "Long-term split": "חלוקה לטווח ארוך", "None picked": "לא נבחר כלום",
    "Not now": "לא עכשיו", "Yes": "כן", "Skipped": "דולג", "None yet": "עדיין אין",
    "Use whole percentages, such as 60.": "השתמשו באחוזים שלמים, כמו 60.",
    "It needs to be 100%, or leave it empty to skip.": "צריך להגיע ל־100%, או להשאיר ריק ולדלג.",
    "Choose what kind of fund it is and where it's held.": "בחרו את סוג הקרן ואיפה היא מוחזקת.",
    "Pick a fund from the suggestions, or type its number or ticker.": "בחרו קרן מההצעות, או הקלידו מספר או טיקר.",
    "The file starts after the account opened, so the cash can't be worked out.": "הקובץ מתחיל אחרי פתיחת החשבון, ולכן אי אפשר לחשב את המזומן.",
    "Find each fund by name, TASE number or ticker, and type how many units you have. You can also do this later.":
        "מוצאים כל קרן לפי שם, מספר בבורסה או טיקר, ומקלידים כמה יחידות יש. אפשר גם לעשות את זה אחר כך.",
    "Type the fund's number or ticker.": "הקלידו את המספר או הטיקר של הקרן.",
    "That's the most setup can take. Add the rest from Accounts.": "זה המקסימום להגדרה הראשונית. את השאר אפשר להוסיף בעמוד החשבונות.",
    "If it's right, add it once more and we'll keep it.": "אם הוא נכון, הוסיפו אותו שוב והוא יישמר.",
    # Sign-in
    "Sign in": "כניסה", "Use the passkey on your phone or laptop.": "השתמשו במפתח הגישה בטלפון או במחשב.",
    "Sign in with passkey": "כניסה עם מפתח גישה", "Create passkey": "יצירת מפתח גישה", "Create your passkey": "יצירת מפתח גישה",
    "This links your device to the app. You will use Face ID, a fingerprint or your device PIN to sign in.":
        "זה מקשר את המכשיר לאפליקציה. בכניסה תשתמשו ב־Face ID, בטביעת אצבע או בקוד של המכשיר.",
    # Mistakes on these forms
    "Type something to save.": "צריך להקליד משהו כדי לשמור.", "Name and a valid bucket are required.": "צריך שם וייעוד תקין.",
    "Units only apply to a fund with a market price (a ticker or TASE number).":
        "יחידות מתאימות רק לקרן עם מחיר שוק (טיקר או מספר קרן בבורסה).",
    "Target % is 0 to 100 and the unit price is a positive number.": "היעד הוא בין 0 ל־100, ומחיר היחידה הוא מספר חיובי.",
    "The purchase date can't be in the future, and its cost must be a positive number.":
        "תאריך הקנייה לא יכול להיות בעתיד, והעלות צריכה להיות מספר חיובי.",
    "Check the opening date: it can't be in the future.": "כדאי לבדוק את תאריך הפתיחה: הוא לא יכול להיות בעתיד.",
    "The balance can't be negative.": "היתרה לא יכולה להיות שלילית.", "Give the fund a name.": "צריך לתת לקרן שם.",
    "The target is a number from 0 to 100.": "היעד הוא מספר בין 0 ל־100.",
    "Page not found": "העמוד לא נמצא", "That didn't work": "זה לא הצליח",
    "There is nothing at this address.": "אין כלום בכתובת הזו.",
    # Errors that reach these pages
    "That can't be changed": "אי אפשר לשנות את זה", "Back to the overview": "חזרה לסקירה",
    "save the split before approving": "צריך לשמור את החלוקה לפני האישור.",
    "Check the units and amount": "כדאי לבדוק את היחידות ואת הסכום.",
    "That fund doesn't exist": "הקרן הזו לא קיימת.",
    "Type an amount such as 1,250 or 12.50.": "הקלידו סכום כמו 1,250 או 12.50.",
    "Type a number such as 1,250 or 12.50.": "הקלידו מספר כמו 1,250 או 12.50.",
    "That number is too large.": "המספר גדול מדי.",
    "That couldn't be saved right now. Try again in a minute.": "לא הצלחנו לשמור כרגע. נסו שוב בעוד דקה.",
    "The app couldn't read its data right now. Try again in a minute.": "לא הצלחנו לקרוא את הנתונים כרגע. נסו שוב בעוד דקה.",
    "An amount such as 1,250 or 12.50": "סכום כמו 1,250 או 12.50", "A number such as 12 or 12.5": "מספר כמו 12 או 12.5", "amounts cannot be negative": "סכום לא יכול להיות שלילי.",
    # Trading layout: tabs, today's map, the Funds table, a fund's page and the session's confirm step
    "Month": "החודש", "Exit": "יציאה", "Cancel": "ביטול", "All": "הכל", "Short": "קצר", "Long": "ארוך",
    "Hishtalmut / IRA": "השתלמות / IRA", "1M": "חודש", "1Y": "שנה",
    "Updated: {date}": "עודכן: {date}", "Prices from {date}": "מחירים מ־{date}", "After tax": "אחרי מס",
    "Touch and drag the chart to read any day.": "געו בגרף וגררו כדי לקרוא כל יום.", "Hover the chart to read any day.": "העבירו את העכבר על הגרף כדי לקרוא כל יום.",
    "Today's map": "המפה של היום", "Bigger = more of your money · red/green = today's move": "גדול יותר = חלק גדול יותר מהכסף · אדום/ירוק = התנועה היום",
    "All goals": "כל היעדים", "goal {amount}": "יעד {amount}",
    "Save anyway": "לשמור בכל זאת",
    "Date passed": "התאריך עבר", "Not reachable": "לא בר השגה", 
    "Date passed. Mark it done or pick a new date.": "התאריך עבר. אפשר לסמן כבוצע או לבחור תאריך חדש.",
    "Needs {amount} more a month.": "חסרים עוד {amount} בחודש.",
    "Not reachable by this date. Move it to {date} or lower it to {amount}.":
        "אי אפשר להגיע עד התאריך הזה. אפשר לדחות ל־{date} או להקטין ל־{amount}.",
    "Not reachable by this date. Move it to {date}.": "אי אפשר להגיע עד התאריך הזה. אפשר לדחות ל־{date}.",
    "Not reachable by this date. Lower it to {amount}.": "אי אפשר להגיע עד התאריך הזה. אפשר להקטין ל־{amount}.",
    "Not reachable by this date.": "אי אפשר להגיע עד התאריך הזה.",
    "This moves {amount} away from {name}, which would fall behind.": "זה מעביר {amount} מהיעד {name}, שייכנס לפיגור.",
    "This moves {amount} away from {name}, which could no longer be reached by its date.":
        "זה מעביר {amount} מהיעד {name}, ואי אפשר יהיה להגיע אליו עד התאריך שלו.",
    "This moves {amount} away from {name}, which would no longer be fully funded.":
        "זה מעביר {amount} מהיעד {name}, והוא כבר לא יהיה ממומן במלואו.",
    "{name} would fall behind.": "היעד {name} ייכנס לפיגור.",
    "{name} could no longer be reached by its date.": "אי אפשר יהיה להגיע ליעד {name} עד התאריך שלו.",
    "1 goal can't be reached by its date.": "ליעד אחד אי אפשר להגיע עד התאריך שלו.",
    "{n} goals can't be reached by their date.": "ל־{n} יעדים אי אפשר להגיע עד התאריך שלהם.", "New goal": "יעד חדש", "Your goals need": "היעדים שלכם דורשים",
    "Months left": "חודשים שנותרו", "From": "מקור",
    "Price": "מחיר", "Chg %": "שינוי %", "Chg ₪": "שינוי ₪",
    "Money market": "כספית", "Semiconductors": "שבבים", "Bitcoin": "ביטקוין", "+{n} more": "+{n} נוספות",
    "Outside the ±{band}% band": "מחוץ לטווח ±{band}%",
    "mark a fund more than {band}% away from its target share.": "מסמנים קרן שרחוקה יותר מ־{band}% מהחלק שנקבע לה.",
    "Green rings are your purchases.": "העיגולים הירוקים הם הקניות שלכם.", "History": "היסטוריה",
    "Gain": "רווח", "Gain %": "רווח %", "Tax estimate": "הערכת מס",
    "Draft · saved": "טיוטה · נשמרה", "Locked {date}": "ננעל ב־{date}",
    "The app doesn't place orders. Place these at your broker; once you approve, this becomes your checklist, and ticking a purchase adds it to the fund.":
        "האפליקציה לא שולחת פקודות. מבצעים אותן אצל הברוקר; אחרי האישור, זו רשימת המשימות, וסימון קנייה מוסיף אותה לקרן.",
    "Targets are set on each bucket's Edit funds page.": "היעדים נקבעים בעמוד עריכת הקרנות של כל ייעוד.",
    "Copy for broker": "העתקה לברוקר", "Copied": "הועתק", "Copy failed: select the orders by hand": "ההעתקה לא הצליחה: סמנו את הפקודות ידנית",
    "Approve {n} orders?": "לאשר {n} פקודות?", "Approve {n} orders · {amount}": "אישור {n} פקודות · {amount}",
    "Approve 1 order?": "לאשר פקודה אחת?", "Approve 1 order · {amount}": "אישור פקודה אחת · {amount}",
    "This saves them to the decision log and, once you approve, locks {month}. You can't edit it afterwards.":
        "הפקודות נשמרות ביומן ההחלטות, ואחרי האישור, {month} ננעל. אי אפשר לערוך אותו אחר כך.",
    # Importing a broker file
    "Funds from your broker file start without a target. Set them on Edit funds after setup.":
        "לקרנות מקובץ בית ההשקעות אין עדיין יעד. קובעים אותו בעריכת קרנות אחרי ההגדרה.",
    "Import from broker file": "ייבוא מקובץ של הברוקר",
    "Download your transactions (תנועות היסטוריות) from your broker's site, and if you can, your holdings (יתרות מקוונות) too. You see everything before anything is saved. The files are read and thrown away, and your account number and name are never read.":
        "הורידו מאתר הברוקר את התנועות (תנועות היסטוריות), ואם אפשר גם את היתרות (יתרות מקוונות). תראו הכול לפני ששומרים משהו. הקבצים נקראים ונזרקים, ומספר החשבון והשם שלכם לא נקראים בכלל.",
    "Broker": "ברוקר", "Transactions file (.xlsx)": "קובץ תנועות (.xlsx)",
    "Holdings file (.xlsx), optional but recommended": "קובץ יתרות (.xlsx), לא חובה אבל מומלץ",
    "Preview": "תצוגה מקדימה", "Check before saving": "בדיקה לפני שמירה",
    "Nothing is saved until you confirm. Untick a fund to leave it out.": "שום דבר לא נשמר עד שמאשרים. הסירו סימון מקרן כדי להשאיר אותה בחוץ.",
    "No holdings file, so units are what the transactions add up to, and sells are not checked.":
        "אין קובץ יתרות, ולכן היחידות הן מה שהתנועות מסתכמות בו, ומכירות לא נבדקות.",
    "foreign currency": "מטבע חוץ", "Owner of these funds": "הבעלים של הקרנות",
    "Skipped rows (not purchases or sales, but they count toward free cash):": "שורות שדולגו (לא קניות או מכירות, אבל הן נספרות במזומן הפנוי):",
    "Skipped rows (not purchases or sales):": "שורות שדולגו (לא קניות או מכירות):",
    "Type the units shown in the Psagot app. Left empty, this fund is not saved.": "הקלידו את מספר היחידות שמופיע באפליקציה של פסגות. אם נשאר ריק, הקרן לא תישמר.",
    "Estimated from the day's price range. Check against the Psagot app.": "הערכה לפי טווח המחירים של אותו יום. כדאי לבדוק מול האפליקציה של פסגות.",
    "This fund can't be saved from the file. Add it by hand.": "אי אפשר לשמור את הקרן מהקובץ. הוסיפו אותה ידנית.",
    "No exchange rate was found, so this fund can't be saved now. Try again later.": "לא נמצא שער חליפין, ולכן אי אפשר לשמור את הקרן כרגע. נסו שוב מאוחר יותר.",
    "Each balance is worked out from the units and the latest price.": "כל יתרה מחושבת לפי היחידות והמחיר האחרון.",
    "Type the units as a number, 0 or more.": "הקלידו את היחידות כמספר, 0 או יותר.",
    "No current price was found for some funds, so they have no balance yet. Type it on the fund page.":
        "לחלק מהקרנות לא נמצא מחיר עדכני, ולכן אין להן עדיין יתרה. הקלידו אותה בדף הקרן.",
    "Free cash": "מזומן פנוי", "Amount ₪": "סכום ₪",
    "Worked out from the file. Right only if the file starts on the day the account opened.": "חושב מהקובץ. נכון רק אם הקובץ מתחיל ביום פתיחת החשבון.",
    "Type the free cash as an amount in shekels.": "הקלידו את המזומן הפנוי כסכום בשקלים.",
    "How to get the files": "איך משיגים את הקבצים",
    "In Psagot open the account's History, set the start date to the day the account opened, and export to Excel. Attach only this file.": 'בפסגות פותחים את ההיסטוריה של החשבון, קובעים את תאריך ההתחלה ליום פתיחת החשבון ומייצאים לאקסל. מצרפים רק את הקובץ הזה.',
    "The file has no units, so they are estimated from each day's closing price.": 'בקובץ אין כמויות, ולכן הן מוערכות לפי שער הסגירה של אותו יום.',
    'For this broker attach only the transactions file.': 'בבית ההשקעות הזה מצרפים רק את קובץ התנועות.',
    'Transactions: in Excellence\'s trading system open "תנועות היסטוריות" (historical transactions), set the start date to the day the account opened, and export to Excel.':
        'תנועות: במערכת המסחר של אקסלנס פתחו את "תנועות היסטוריות", הגדירו כתאריך התחלה את היום שבו החשבון נפתח, וייצאו לאקסל.',
    'Holdings (optional): open "יתרות מקוונות" (online balances) and export to Excel.':
        'יתרות (לא חובה): פתחו את "יתרות מקוונות" וייצאו לאקסל.',
    "Free cash is worked out from the transactions file, so it is only right when the file starts on the day the account opened.":
        "המזומן הפנוי מחושב מקובץ התנועות, ולכן הוא נכון רק אם הקובץ מתחיל ביום שבו החשבון נפתח.",
    "The account number at the top of the files is never read or saved.": "מספר החשבון שבראש הקבצים לא נקרא ולא נשמר אף פעם.",
    "Sold: units will be 0.": "נמכרה: מספר היחידות יהיה 0.", "Joint": "משותף", "Matches your fund": "תואם לקרן שלכם", "Invested": "הושקע",
    "New fund. Goal": "קרן חדשה. ייעוד", "Emergency": "חירום", "Save these funds": "שמירת הקרנות",
    "Estimated: older than the file, at the broker's average cost": "הערכה: ישן יותר מהקובץ, לפי עלות ממוצעת של הברוקר",
    "Imported from the broker file. Check the funds below.": "הייבוא מקובץ הברוקר הושלם. כדאי לבדוק את הקרנות שלמטה.",
    "estimate uses the broker's average cost": "ההערכה לפי העלות הממוצעת של הברוקר",
    "history shows more units than the holdings file": "ההיסטוריה מראה יותר יחידות מקובץ היתרות",
    "sells exceed the purchases in the file": "המכירות גדולות מהקניות שבקובץ",
    "Choose a broker.": "בחרו ברוקר.", "Attach the transactions file.": "צרפו את קובץ התנועות.",
    "No purchases or holdings were found in the files.": "לא נמצאו קניות או יתרות בקבצים.",
    "This is not an Excel (.xlsx) file.": "זה לא קובץ אקסל (.xlsx).",
    "The file is too large to read.": "הקובץ גדול מדי לקריאה.", "The file is larger than 5 MB.": "הקובץ גדול מ־5MB.",
    "This Excel file could not be read.": "לא הצלחנו לקרוא את קובץ האקסל.",
    "This is not the transactions file: its column headings were not found.": "זה לא קובץ התנועות: לא נמצאו בו כותרות העמודות.",
    "This is not the holdings file: its column headings were not found.": "זה לא קובץ היתרות: לא נמצאו בו כותרות העמודות.",
    "A row in the transactions file could not be read.": "לא הצלחנו לקרוא שורה בקובץ התנועות.",
    "A row in the holdings file could not be read.": "לא הצלחנו לקרוא שורה בקובץ היתרות.",
    # Passkeys
    "A new passkey was added on {date}. If it wasn't you, remove it.": "ב־{date} נוסף מפתח גישה. אם זה לא אתם, הסירו אותו.",
    "For safety, sign in again first.": "מטעמי בטיחות, היכנסו קודם מחדש.",
    "After signing in, come back to Your passkeys from Settings.": "אחרי הכניסה, חוזרים אל מפתחות הגישה שלכם דרך ההגדרות.",
    "Sign out and sign in again": "יציאה וכניסה מחדש",
    "Your passkeys": "מפתחות הגישה שלכם",
    "Passphrase and Face ID": "ביטוי סיסמה ו-Face ID",
    "Passkey": "מפתח גישה",
    "Dismiss": "סגירה",
    "A recovery link was made for you on {date}.": "ב־{date} נוצר עבורכם קישור שחזור.",
    "A one-time link for {name}. Open it on the new device. It is shown only now.": "קישור חד־פעמי עבור {name}. פותחים אותו במכשיר החדש. הוא מוצג רק עכשיו.",
    "Copy failed: select the link by hand": "ההעתקה לא הצליחה: סמנו את הקישור ידנית",
    "Copy link": "העתקת הקישור",
    "Used for this sign-in": "בשימוש בכניסה הזו",
    "Added {date}": "נוסף ב־{date}",
    "Last used {date}": "שימוש אחרון ב־{date}",
    "Not used to sign in yet": "עוד לא שימש לכניסה",
    "The link works once, for 15 minutes.": "הקישור פועל פעם אחת, במשך 15 דקות.",
    "Add a passkey on another device": "הוספת מפתח גישה במכשיר אחר",
    "If {name} can't sign in, make a link that works once, for 24 hours. They will see that you did.": "אם אין אל {name} דרך להיכנס, אפשר ליצור קישור שפועל פעם אחת, במשך 24 שעות. בחשבון של {name} תופיע הודעה על כך.",
    "Make a recovery link for {name}": "יצירת קישור שחזור עבור {name}",
    "Add another first.": "קודם מוסיפים עוד אחד.",
    "Invite your partner": "הזמנת בן או בת הזוג",
    "They get their own sign-in and see the same household. The link works once, for 24 hours.": "תהיה להם כניסה משלהם לאותם נתונים של משק הבית. הקישור פועל פעם אחת, במשך 24 שעות.",
    "Their name": "השם שלהם",
    "Make an invitation link": "יצירת קישור הזמנה",
    "Type a name that is not already used.": "הקלידו שם שעוד לא בשימוש.",
    # RiseUp
    "A suggested monthly amount from your RiseUp data.": "הצעה לסכום החודשי, לפי הנתונים שלכם ב־RiseUp.",
    "On the monthly session, one tap suggests how much can be put aside, from your RiseUp data.": "בפגישה החודשית, בלחיצה אחת תוצג הצעה כמה אפשר לשים בצד, לפי הנתונים שלכם ב־RiseUp.",
    "RiseUp's code gives read access to your balances and budget. When making it, choose only balances:read and budget:read. It lasts at most 30 days.": "הקוד של RiseUp נותן גישת קריאה ליתרות ולתקציב. ביצירת הקוד בוחרים רק balances:read ו־budget:read. הוא תקף לכל היותר 30 יום.",
    "Both of you can use the suggestion and see its lines. The code is stored encrypted on this server.": "שניכם יכולים להשתמש בהצעה ולראות את הפירוט שלה. הקוד נשמר מוצפן בשרת הזה.",
    "Make or revoke a code at RiseUp": "יצירה או ביטול של קוד ב־RiseUp",
    "Connected.": "החיבור נשמר.",
    "Connected by {name}.": "החיבור נעשה מהחשבון של {name}.",
    "The code expires on {date} at the latest.": "תוקף הקוד יפוג לכל המאוחר ב־{date}.",
    "Disconnecting removes the code from this server. To cancel the code itself, revoke it at RiseUp.": "ניתוק מוחק את הקוד מהשרת הזה. כדי לבטל את הקוד עצמו, מבטלים אותו ב־RiseUp.",
    "Disconnect": "ניתוק", "Connect": "חיבור", "Replace the code": "החלפת הקוד",
    "RiseUp code": "קוד RiseUp", "Check and save": "בדיקה ושמירה",
    "After signing in, come back to RiseUp from Settings.": "אחרי הכניסה, חוזרים ל־RiseUp דרך ההגדרות.",
    "Safety cushion to leave in the bank (₪)": "כרית ביטחון שנשארת בבנק (₪)",
    "Leave empty to use your monthly living expenses ({amount}).": "אם משאירים ריק, יילקחו הוצאות המחיה החודשיות ({amount}).",
    "This is not a RiseUp code. A code starts with riseup_pat_.": "זה לא קוד של RiseUp. קוד מתחיל ב־riseup_pat_.",
    "The saved RiseUp code can't be read any more. Connect again.": "אי אפשר לקרוא יותר את הקוד השמור של RiseUp. צריך לחבר מחדש.",
    "RiseUp can't be reached right now.": "אין כרגע גישה ל־RiseUp.",
    "RiseUp's answer has changed since this app was written, so there is no suggestion.": "התשובה של RiseUp השתנתה מאז שהאפליקציה נכתבה, ולכן אין הצעה.",
    "RiseUp has no forecast for the accounts: they weren't updated in the last 2 days, or there is rolling credit.": "אין ב־RiseUp תחזית לחשבונות: הם לא התעדכנו ביומיים האחרונים, או שיש אשראי מתגלגל.",
    "The RiseUp code expired or was revoked. Connect again.": "תוקף הקוד של RiseUp פג או שהוא בוטל. צריך לחבר מחדש.",
    "The RiseUp code is missing a permission: balances:read and budget:read are needed.": "לקוד של RiseUp חסרה הרשאה: נדרשות balances:read ו־budget:read.",
    "RiseUp asks to wait. Try again in a minute.": "RiseUp מבקשים להמתין. אפשר לנסות שוב בעוד דקה.",
    "The RiseUp connection has expired.": "תוקף החיבור ל־RiseUp פג.",
    "Suggest from RiseUp": "הצעה לפי RiseUp", "Suggested from RiseUp": "ההצעה לפי RiseUp",
    "Expected in {account} on {date}": "צפוי בחשבון {account} ב־{date}",
    "Everyday spending still planned": "הוצאות שוטפות שעוד מתוכננות",
    "Safety cushion": "כרית ביטחון", "Suggested amount": "הסכום המוצע",
    "By this calculation there is nothing to put aside.": "לפי החישוב הזה אין מה לשים בצד.",
    "No safety cushion is set.": "לא הוגדרה כרית ביטחון.", "Set a safety cushion": "הגדרת כרית ביטחון",
    "Spending without a plan isn't included, and not every card charge due after {date} may be known.": "הוצאות ללא תכנון לא נכללות, וייתכן שלא כל חיובי הכרטיס שיחולו אחרי {date} ידועים.",
    "Card purchases billed after {date}": "קניות בכרטיס שיחויבו אחרי {date}",
    "RiseUp has no plan for this month's everyday spending yet, so there is no suggestion.": "ב־RiseUp עדיין אין תכנון להוצאות השוטפות של החודש, ולכן אין הצעה.",
    "Accounts RiseUp hasn't updated in the last 2 days are left out.": "חשבונות ש־RiseUp לא עדכנו ביומיים האחרונים לא נכללים.",
    "The file couldn't be made. Nothing was changed. Try again.": "לא הצלחנו להכין את הקובץ. שום דבר לא השתנה. נסו שוב.",
    "After signing in, come back to Settings to download your data.": "אחרי הכניסה, חזרו להגדרות כדי להוריד את הנתונים.",
    "Your data and backups": "הנתונים והגיבויים שלכם",
    "Last good backup: {date}": "הגיבוי התקין האחרון: {date}", "No backup yet": "עדיין אין גיבוי",
    "Download as CSV files": "הורדה כקובצי CSV", "Download the full database": "הורדת מסד הנתונים המלא",
    "These files are not encrypted. Anyone who has one can read all your data.":
        "הקבצים האלה לא מוצפנים. כל מי שמחזיק באחד מהם יכול לקרוא את כל הנתונים שלכם.",
    "Automatic copies are kept on this computer. Save one somewhere else too.":
        "עותקים אוטומטיים נשמרים במחשב הזה. כדאי לשמור אחד גם במקום אחר.",
    "There is no backup yet.": "עדיין אין גיבוי.",
    "The latest backup didn't work. It is tried again every hour.": "הגיבוי האחרון לא הצליח. ננסה שוב בכל שעה.",
    "The disk that holds your data or backups is almost full.": "הדיסק שבו נמצאים הנתונים או הגיבויים כמעט מלא.",
}

# What the page scripts write while someone types (static/fund-lookup.js, static/add-several.js).
JS = {
    "That couldn't be saved right now. Try again in a minute.": "לא הצלחנו לשמור כרגע. נסו שוב בעוד דקה.",
    "fund": "קרן", "ETF": "קרן סל", "stock": "מניה",
    "The TASE number from your broker's app, or a ticker like VOO.": "מספר הקרן בבורסה מהאפליקציה של בית ההשקעות, או טיקר כמו VOO.",
    "A deposit or cash: type its name and how much is in it today.": "פיקדון או מזומן: הקלידו שם וכמה כסף יש בו היום.",
    "Looking up {q}…": "מחפשים את {q}…",
    "Couldn't find {q}. Check the number, or type a name and add it anyway.":
        "לא מצאנו את {q}. כדאי לבדוק את המספר, או להקליד שם ולהוסיף בכל זאת.",
    "{r}% last month": "{r}% בחודש שעבר",
    "Couldn't look it up right now. Type a name and add it anyway.": "אי אפשר לחפש כרגע. אפשר להקליד שם ולהוסיף בכל זאת.",
    "{n} units ≈ {amount} today": "{n} יחידות ≈ {amount} היום",
    "Couldn't find {q}. Check the number or ticker.": "לא מצאנו את {q}. כדאי לבדוק את המספר או הטיקר.",
    "Couldn't find {q}. It will be added under this number.": "לא מצאנו את {q}. היא תתווסף תחת המספר הזה.",
    " · {price} a unit": " · {price} ליחידה",
    " · no daily price, so leave units empty": " · אין מחיר יומי, אז השאירו את היחידות ריקות",
    "Couldn't look it up right now. It will be looked up again when you save.": "אי אפשר לחפש כרגע. החיפוש יחזור בשמירה.",
    "Something went wrong.": "משהו השתבש.", "Cancelled or timed out. Try again.": "בוטל או שהזמן עבר. נסו שוב.",
    "Too many failed attempts. Try again in 15 minutes.": "יותר מדי ניסיונות שנכשלו. נסו שוב בעוד 15 דקות.",
    "This invite code is invalid or has expired.": "קוד ההזמנה לא תקין או שפג תוקפו.",
    "Registration expired. Open the invite link again.": "תוקף ההרשמה פג. פתחו שוב את קישור ההזמנה.",
    "The passkey could not be verified. Open the invite link and try again.": "לא הצלחנו לאמת את מפתח הגישה. פתחו את קישור ההזמנה ונסו שוב.",
    "Malformed sign-in response.": "תגובת הכניסה לא תקינה.", "Sign-in failed.": "הכניסה נכשלה.",
    "Adds up to 100%": "מסתכם ב־100%", "{sum}% so far, {left}% left to place": "{sum}% עד עכשיו, נשארו {left}% לחלק",
    "{sum}%, which is {over}% too much": "{sum}%, כלומר {over}% יותר מדי",
}

# Sentences the app builds in Python, with {name} for each part that changes. Each part is
# translated in turn, so a bucket name or a date inside a sentence comes out in Hebrew too.
PATTERNS = [
    ("to record money taken out, choose a bucket and an amount above zero",
     "כדי לרשום כסף שהוצא, בוחרים ייעוד וסכום גדול מאפס"),
    ("{pct}% of {target} target", "{pct}% מהיעד של {target}"),
    ("{pct}% of {target} target.", "{pct}% מהיעד של {target}."),
    ("{pct}% of savings", "{pct}% מהחיסכון"),
    ("updated {date}", "עודכן ב־{date}"),
    ("{funded} of {target}", "{funded} מתוך {target}"),
    ("At this rate, reached in {months}", "בקצב הזה, יושג בעוד {months}"),
    ("since {date}", "מאז {date}"),
    ("Prices arrive overnight for {name}.", "המחירים של {name} יגיעו במהלך הלילה."),
    ("{name}'s price arrives the next time you open the app online.", "המחיר של {name} יגיע בפעם הבאה שהאפליקציה תיפתח עם אינטרנט."),
    ("No price found for {name}.", "לא נמצא מחיר עבור {name}."),
    ("Check its number or ticker.", "כדאי לבדוק את המספר או הטיקר."),
    ("{name}'s price is from {date}.", "המחיר של {name} הוא מ־{date}."),
    ("{name}'s returns are from {date}.", "התשואות של {name} הן מ־{date}."),
    ("No returns found for {name}.", "לא נמצאו תשואות עבור {name}."),
    ("Check its number.", "כדאי לבדוק את המספר."),
    ("Exchange rates are from {date}.", "שערי החליפין הם מ־{date}."),
    ("Exchange rates haven't arrived yet.", "שערי החליפין עוד לא הגיעו."),
    ("The consumer price index is from {date}.", "מדד המחירים לצרכן הוא מ־{date}."),
    ("The consumer price index hasn't arrived yet.", "מדד המחירים לצרכן עוד לא הגיע."),
    ("The S&P 500 comparison is from {date}.", "ההשוואה ל־S&P 500 היא מ־{date}."),
    ("The S&P 500 comparison has no prices yet.", "להשוואה ל־S&P 500 עוד אין מחירים."),
    ("The fund search list is from {date}.", "רשימת הקרנות לחיפוש היא מ־{date}."),
    ("The fund search list hasn't arrived yet.", "רשימת הקרנות לחיפוש עוד לא הגיעה."),
    ("{name} has no balance yet.", "עדיין אין יתרה עבור {name}."),
    ("{name} was last updated on {date}.", "{name} עודכן לאחרונה ב־{date}."),
    ("{month}'s session isn't approved yet.", "הפגישה של {month} עוד לא אושרה."),
    ("{name} moved {pct} since {date} (estimate).", "{name}: שינוי של {pct} מאז {date} (הערכה)."),
    ("{market} is {pct}% of your money, above your {limit}% setting.",
     "{market}: {pct}% מהכסף שלכם, מעל ההגדרה של {limit}%."),
    ("{n} balances need updating: {names}.", "צריך לעדכן {n} יתרות: {names}."),
    ("The RiseUp connection expires on {date}.", "תוקף החיבור ל־RiseUp יפוג ב־{date}."),
    ("The last good backup is from {date}.", "הגיבוי התקין האחרון הוא מ־{date}."),
    ("Buy {units} units of {fund}", "קנייה של {units} יחידות של {fund}"),
    ("Sell {units} units of {fund}", "מכירה של {units} יחידות של {fund}"),
    ("Buy {fund}", "קנייה: {fund}"), ("Sell {fund}", "מכירה: {fund}"),
    ("Invest in {bucket}", "השקעה ב{bucket}"), ("Move to {bucket}", "העברה ל{bucket}"),
    ("Left as cash from {portfolio}", "נשאר במזומן מ{portfolio}"),
    ("The emergency fund covers {months} months, below your {min}-month minimum.",
     "קרן החירום מספיקה ל־{months} חודשים, פחות מהמינימום שלכם, {min} חודשים."),
    ("{amount} would bring it to {min} months.", "{amount} יביאו אותה ל־{min} חודשים."),
    ("Set your monthly living expenses in Settings to track emergency fund coverage.",
     "הגדירו את הוצאות המחיה החודשיות בהגדרות כדי לעקוב אחרי קרן החירום."),
    ("Brings the emergency fund toward {n} months of living expenses.", "מקרב את קרן החירום ל־{n} חודשי מחיה."),
    ("Keeps on schedule: {names}.", "שומר על לוח הזמנים: {names}."),
    ("Everything left goes to long-term savings.", "כל השאר הולך לחיסכון לטווח ארוך."),
    ("{before}% → {after}% (target {target}%)", "{before}% ← {after}% (יעד {target}%)"),
    ("Set a target % for each fund in the {portfolio} on the Accounts page, and the calculator will split the money between them.",
     "הגדירו יעד באחוזים לכל קרן ב{portfolio} בעמוד החשבונות, והמחשבון יחלק ביניהן את הכסף."),
    ("The targets add up to {n}%, not 100%.", "סכום היעדים הוא {n}%, לא 100%."),
    ("Shares are compared against them as they are.", "החלקים מושווים אליהם כמו שהם."),
    ("No unit price yet for {names}, so those show an amount instead of units.",
     "עדיין אין מחיר ליחידה עבור {names}, אז מוצג סכום במקום יחידות."),
    ("Left out, because no price was ever found for {names}.", "לא נכללו, כי מעולם לא נמצא מחיר עבור {names}."),
    ("Check the number or ticker.", "כדאי לבדוק את המספר או הטיקר."),
    ("Buying alone brings every fund within its band, so nothing needs selling.",
     "קנייה לבדה מחזירה כל קרן לטווח, אז אין צורך למכור."),
    ("the split adds up to {split}, but this month's savings are {savings}",
     "סכום החלוקה הוא {split}, אבל החיסכון החודש הוא {savings}."),
    ("{months} months of living costs.", "{months} חודשי מחיה."),
    ("Goal: {low}–{high}.", "היעד: {low}–{high}."),
    ("{n} funds are outside the ±{band}% band.", "{n} קרנות מחוץ לטווח של ±{band}%."),
    ("Every fund is inside the ±{band}% band.", "כל הקרנות בתוך הטווח של ±{band}%."),
    ("{n} funds.", "{n} קרנות."),
    ("{now}% now", "{now}% עכשיו"), ("target {target}%", "יעד {target}%"),
    ("{share}% of this bucket", "{share}% מהייעוד"),
    ("{month} is approved and locked", "{month} אושר ונעול."),
    ("Check the numbers for {name}: units and money are positive, target is 0 to 100.",
     "כדאי לבדוק את המספרים של {name}: יחידות וסכומים חיוביים, והיעד בין 0 ל־100."),
    ("Added {n}.", "נוספו {n}."),
    ("In {duration}", "בעוד {duration}"),
    ("{label}: the year should be {year} or later.", "{label}: השנה צריכה להיות {year} או מאוחר יותר."),
    ("{goal} ({amount} by {year})", "{goal} ({amount} עד {year})"), ("{goal} (by {year})", "{goal} (עד {year})"),
    ("{goal} ({amount})", "{goal} ({amount})"),
    ("{account} (already added from your broker file)", "{account} (כבר נוספו מקובץ בית ההשקעות)"),
    ("{symbol} was already added from your broker file.", "{symbol} כבר נוספה מקובץ בית ההשקעות."),
    ("{account} (nothing to save until you add its funds)", "{account} (אין מה לשמור עד שמוסיפים קרנות)"),
    ("Yes, expenses of {amount} a month", "כן, הוצאות של {amount} בחודש"), ("Up to {n}%", "עד {n}%"), ("{n} added", "נוספו {n}"),
    ("{part} {n}%", "{part} {n}%"),
    ("The split adds up to {n}%.", "החלוקה מסתכמת ב־{n}%."),
    ("We couldn't find {symbol}.", "לא מצאנו את {symbol}."),
    ("{label}: please type an amount in shekels.", "{label}: הקלידו סכום בשקלים."),
    ("{label}: pick a track from the suggestions, or type its fund number.", "{label}: בחרו מסלול מההצעות, או הקלידו את מספר הקופה."),
    ("Would owe about {amount} if withdrawn now; counted as tax-free since no early withdrawal is planned.",
     "במשיכה עכשיו יהיה מס של בערך {amount}; נספר כפטור כי לא מתוכננת משיכה מוקדמת."),
    ("{label}: type a whole number from {low} to {high}.", "{label}: הקלידו מספר שלם בין {low} ל־{high}."),
    ("{label}: type a number from {low} to {high}.", "{label}: הקלידו מספר בין {low} ל־{high}."),
    ("{label}: type an amount such as 12,000.", "{label}: הקלידו סכום כמו 12,000."),
    ("{name} wasn't saved: check the target date, including the year.", "{name} לא נשמר: כדאי לבדוק את תאריך היעד, כולל השנה."),
    ("{name} has no daily price, so units can't value it.", "ל־{name} אין מחיר יומי, אז אי אפשר לתמחר אותה לפי יחידות."),
    ("Add it with Add a fund and type its balance instead.", "אפשר להוסיף אותה דרך הוספת קרן ולהקליד את היתרה."),
]
# Most specific first, so "{share}% of this bucket" wins over "{funded} of {target}".
PATTERNS = [(re.compile(re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>.+?)", re.escape(e))), h)
            for e, h in sorted(PATTERNS, key=lambda p: -len(re.sub(r"\{\w+\}", "", p[0])))]

TYPED = {"name", "fund", "names", "source", "symbol"}
# Parts that are usually one of the app's own words, but can be something typed (a goal "for something
# else", a setup label): only an exact word from HE is translated, never a pattern inside them.
WORDS = {"goal", "label", "account", "part"}

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
HE_MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר",
             "דצמבר"]
_ABBR = "|".join(m[:3] for m in MONTHS)
_DAY = re.compile(rf"\b(\d{{1,2}}) ({_ABBR}) (\d{{4}})\b")
_MONTH = re.compile(rf"\b({'|'.join(MONTHS)}|{_ABBR})(?= \d{{4}}\b)")  # only with a year, so "May Growth Fund" stays
_DURATION = re.compile(r"(?:(\d+) years?)?(?:, )?(?:(\d+) months?)?")


def _month_he(name: str) -> str:
    return HE_MONTHS[[m[:3] for m in MONTHS].index(name[:3])]


def _count(n: int, one: str, two: str, many: str) -> str:
    return one if n == 1 else two if n == 2 else f"{n} {many}"


def _dates(text: str) -> str:
    """'14 Dec 2026' -> '14 בדצמבר 2026', 'October 2026' and 'Oct 2026' -> 'אוקטובר 2026'."""
    text = _DAY.sub(lambda m: f"{m[1]} ב{_month_he(m[2])} {m[3]}", text)
    return _MONTH.sub(lambda m: _month_he(m[1]), text)


def tr(text, lang: str) -> str:
    """A sentence the app built in English, in `lang`. Anything it doesn't know stays English."""
    if lang != "he" or not text:
        return text
    text = str(text)
    if text in HE:
        return HE[text]
    if text in MONTHS:
        return _month_he(text)
    if (d := _DURATION.fullmatch(text)) and any(d.groups()) and any(int(g) for g in d.groups() if g):
        years, months = (int(g) if g else 0 for g in d.groups())
        parts = [_count(years, "שנה", "שנתיים", "שנים") if years else "",
                 _count(months, "חודש", "חודשיים", "חודשים") if months else ""]
        return re.sub(r" ו(\d)", r" ו־\1", " ו".join(p for p in parts if p))
    # Several notes or sentences run together: one at a time, so a pattern never spans two.
    if len(pieces := text.split(" · ")) > 1:
        return " · ".join(tr(p, lang) for p in pieces)
    if len(pieces := re.split(r"(?<=\.) (?=[A-Z0-9₪\u2066])", text)) > 1:
        return " ".join(tr(p, lang) for p in pieces)
    for pattern, hebrew in PATTERNS:
        if m := pattern.fullmatch(text):
            # Names people typed (funds, goals, sources) stay exactly as typed; the app's own words are translated.
            parts = {k: v if k in TYPED else HE.get(v, v) if k in WORDS else tr(v, lang) for k, v in m.groupdict().items()}
            if "names" in parts:
                parts["names"] = parts["names"].replace(" and ", " ו־")
            return hebrew.format(**parts)
    if len(pieces := text.split(", ")) > 1 and all(len(p) < 60 for p in pieces):  # a short list, one item at a time
        return ", ".join(tr(p, lang) for p in pieces)
    return _dates(text)


def lang_of(user) -> str:
    return (user or {}).get("language") or "en"


def visitor_lang(request) -> str:
    """Before sign-in: what was picked with the switch, else Hebrew, whatever the browser says."""
    picked = request.cookies.get("lang") if request else None
    return picked if picked in LANGUAGES else "he"


def page_lang(ctx) -> str:
    """The signed-in person's language, or the visitor's before sign-in."""
    if ctx.get("user"):
        return lang_of(ctx["user"])
    return visitor_lang(ctx.get("request"))


@pass_context
def current_lang(ctx) -> str:
    return page_lang(ctx)


def t(message: str, lang: str, /, **values) -> str:
    message = HE.get(message, message) if lang == "he" else message
    return message.format(**values) if values else message


@pass_context
def gettext(ctx, message: str, /, **values) -> str:
    """`{{ _("Signed in as {name}", name=user.name) }}` in a template: the signed-in person's language.
    The text and each value are escaped, except a value that is already markup, such as a link."""
    lang = page_lang(ctx)
    message = Markup.escape(HE.get(message, message) if lang == "he" else message)
    return message.format(**values) if values else message


@pass_context
def tr_filter(ctx, text) -> str:
    return tr(text, page_lang(ctx))


@pass_context
def and_list(ctx, names) -> str:
    """['A', 'B', 'C'] -> 'A, B and C', or 'A, B ו־C' in Hebrew."""
    names = list(names)
    last = " ו־" if lang_of(ctx.get("user")) == "he" else " and "
    return last.join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else "".join(names)


def translated(fn):
    """A date or duration filter whose English result is translated for the signed-in person."""
    @pass_context
    def wrapped(ctx, value, *args, **kwargs):
        return tr(fn(value, *args, **kwargs), lang_of(ctx.get("user")))
    return wrapped


@pass_context
def tr_points(ctx, points):
    """A chart's points with their dates and series names translated, for the reading under it."""
    lang = lang_of(ctx.get("user"))
    return [{**p, "label": tr(p["label"], lang), "values": [{**v, "name": tr(v["name"], lang)} for v in p["values"]]}
            for p in points]
