"""The questions of the skill check, by trade.

UNVERIFIED: written in December 2026 without a trade expert. Pages for our staff say so. After a
change raise VERSION, because old answers are read with the questions they were given for.
"""

from dataclasses import dataclass

VERSION = 1
VERIFIED = False


@dataclass(frozen=True)
class Choice:
    key: str
    en: str
    hi: str
    options: tuple[tuple[str, str], ...]  # English, Hindi
    right: int  # never sent to the worker's page


@dataclass(frozen=True)
class Open:
    key: str
    en: str
    hi: str


TELL = Open(
    "work",
    "Tell us about the last work you did in this trade. What did you do each day?",
    "इस काम में आपने पिछली बार क्या किया? रोज़ का काम बताइए।",
)
SAFE = Open(
    "problem",
    "Tell us about one time something went wrong at work. What did you do?",
    "काम पर कभी कुछ गड़बड़ हुई हो तो बताइए। आपने क्या किया?",
)

GENERAL = (
    Choice(
        "lift",
        "You must lift a heavy box from the floor. How?",
        "फ़र्श से भारी डिब्बा उठाना है। कैसे उठाएँगे?",
        (
            ("Bend the back and pull fast", "कमर झुकाकर झटके से"),
            ("Bend the knees and keep the back straight", "घुटने मोड़कर, कमर सीधी रखकर"),
            ("Hold it far from the body", "शरीर से दूर पकड़कर"),
        ),
        1,
    ),
    Choice(
        "spill",
        "There is oil on the floor. What do you do first?",
        "फ़र्श पर तेल गिरा है। सबसे पहले क्या करेंगे?",
        (
            ("Keep people away and tell the supervisor", "लोगों को दूर रखेंगे और सुपरवाइज़र को बताएँगे"),
            ("Walk around it and go on", "बगल से निकलकर काम करते रहेंगे"),
            ("Pour water on it", "उस पर पानी डालेंगे"),
        ),
        0,
    ),
    Choice(
        "exit",
        "Boxes are standing in front of the emergency exit. Is that all right?",
        "आपातकालीन दरवाज़े के सामने डिब्बे रखे हैं। क्या यह ठीक है?",
        (
            ("Yes, if it is only for one shift", "हाँ, अगर सिर्फ़ एक शिफ्ट के लिए हों"),
            ("Yes, if they are light", "हाँ, अगर हल्के हों"),
            ("No, the exit must always be free", "नहीं, दरवाज़ा हमेशा खाली रहना चाहिए"),
        ),
        2,
    ),
    Choice(
        "label",
        "A can has no label. What do you do?",
        "एक डिब्बे पर कोई लेबल नहीं है। क्या करेंगे?",
        (
            ("Smell it to find out", "सूँघकर पता करेंगे"),
            ("Do not use it, and ask", "इस्तेमाल नहीं करेंगे और पूछेंगे"),
            ("Use it like the others", "बाक़ी की तरह इस्तेमाल करेंगे"),
        ),
        1,
    ),
)
MACHINE = (
    Choice(
        "clean",
        "The machine is dirty inside. When do you clean it?",
        "मशीन अंदर से गंदी है। कब साफ़ करेंगे?",
        (
            ("While it runs slowly", "जब वह धीरे चल रही हो"),
            ("After it is switched off, locked and standing still", "बंद करके, लॉक करके और रुक जाने पर"),
            ("When nobody is looking", "जब कोई न देख रहा हो"),
        ),
        1,
    ),
    Choice(
        "guard",
        "The guard over the moving part is missing. What do you do?",
        "घूमने वाले हिस्से का गार्ड नहीं लगा है। क्या करेंगे?",
        (
            ("Do not start, and tell the supervisor", "मशीन नहीं चलाएँगे और सुपरवाइज़र को बताएँगे"),
            ("Work with more care", "ज़्यादा ध्यान से काम करेंगे"),
            ("Wear gloves and go on", "दस्ताने पहनकर काम करेंगे"),
        ),
        0,
    ),
    Choice(
        "parts",
        "The last ten parts are the wrong size. What do you do?",
        "पिछले दस पीस ग़लत नाप के निकले। क्या करेंगे?",
        (
            ("Mix them with the good ones", "अच्छे पीस में मिला देंगे"),
            ("Go on and count later", "काम जारी रखेंगे, बाद में गिनेंगे"),
            ("Stop, keep them apart and tell someone", "रोकेंगे, अलग रखेंगे और बताएँगे"),
        ),
        2,
    ),
    Choice(
        "sound",
        "The machine makes a new, loud sound. What do you do?",
        "मशीन से नई और तेज़ आवाज़ आ रही है। क्या करेंगे?",
        (
            ("Stop it and call maintenance", "रोककर मेंटेनेंस को बुलाएँगे"),
            ("Finish the shift first", "पहले शिफ्ट पूरी करेंगे"),
            ("Put a hand inside to feel", "हाथ डालकर देखेंगे"),
        ),
        0,
    ),
)
FITTER = (
    Choice(
        "measure",
        "You must measure a shaft to 0.02 mm. With what?",
        "शाफ़्ट को 0.02 मि.मी. तक नापना है। किससे नापेंगे?",
        (
            ("Steel ruler", "स्टील स्केल"),
            ("Vernier caliper", "वर्नियर कैलिपर"),
            ("Measuring tape", "फ़ीता"),
        ),
        1,
    ),
    Choice(
        "bolts",
        "A flange has eight bolts. How do you tighten them?",
        "फ़्लैंज में आठ बोल्ट हैं। कैसे कसेंगे?",
        (
            ("One after the other, each fully", "एक के बाद एक, हर एक पूरा"),
            ("Only four of them", "सिर्फ़ चार"),
            ("Crosswise, in several rounds", "आमने-सामने, कई बार में"),
        ),
        2,
    ),
    Choice(
        "tap",
        "You cut a thread with a tap. What keeps it from breaking?",
        "टैप से चूड़ी काट रहे हैं। टैप न टूटे, इसके लिए क्या करेंगे?",
        (
            ("Turn back often and use oil", "बार-बार थोड़ा पीछे घुमाएँगे और तेल लगाएँगे"),
            ("Push harder", "ज़्यादा ज़ोर लगाएँगे"),
            ("Turn as fast as possible", "जितना हो सके तेज़ घुमाएँगे"),
        ),
        0,
    ),
    Choice(
        "file",
        "A file has no handle. What do you do?",
        "रेती में हैंडल नहीं है। क्या करेंगे?",
        (
            ("Wrap it in cloth", "कपड़ा लपेटेंगे"),
            ("Fit a handle before using it", "पहले हैंडल लगाएँगे"),
            ("Use it for small jobs", "छोटे काम में इस्तेमाल करेंगे"),
        ),
        1,
    ),
)
WELDER = (
    Choice(
        "eyes",
        "What protects your eyes during arc welding?",
        "आर्क वेल्डिंग में आँखें किससे बचती हैं?",
        (
            ("Sunglasses", "धूप का चश्मा"),
            ("Closing the eyes at the start", "शुरू में आँखें बंद करना"),
            ("A welding shield with the right dark glass", "सही काले शीशे वाला वेल्डिंग शील्ड"),
        ),
        2,
    ),
    Choice(
        "damp",
        "The electrodes are damp. What happens?",
        "वेल्डिंग रॉड में नमी है। क्या होगा?",
        (
            ("Holes and cracks in the weld", "वेल्ड में छेद और दरार"),
            ("The weld gets stronger", "वेल्ड मज़बूत होगा"),
            ("Nothing", "कुछ नहीं"),
        ),
        0,
    ),
    Choice(
        "tank",
        "You must weld a drum that had fuel in it. What do you do?",
        "ऐसे ड्रम पर वेल्डिंग करनी है जिसमें तेल या पेट्रोल था। क्या करेंगे?",
        (
            ("Open the lid and start", "ढक्कन खोलकर शुरू करेंगे"),
            (
                "Refuse until it is cleaned, checked and permitted",
                "साफ़ होने, जाँच और परमिट के बिना नहीं करेंगे",
            ),
            ("Weld fast", "जल्दी से वेल्ड कर देंगे"),
        ),
        1,
    ),
    Choice(
        "earth",
        "Where do you fix the earth clamp?",
        "अर्थ क्लैंप कहाँ लगाएँगे?",
        (
            ("On clean metal close to the weld", "वेल्ड के पास साफ़ धातु पर"),
            ("On a gas pipe", "गैस पाइप पर"),
            ("On a painted part", "पेंट वाले हिस्से पर"),
        ),
        0,
    ),
)
ELECTRICIAN = (
    Choice(
        "dead",
        "Before you touch a wire, what do you do?",
        "तार छूने से पहले क्या करेंगे?",
        (
            ("Switch off and trust the switch", "स्विच बंद करके भरोसा कर लेंगे"),
            ("Touch it quickly to see", "जल्दी से छूकर देखेंगे"),
            ("Switch off, lock, and test that it is dead", "बंद करके, लॉक करके, जाँचेंगे कि करंट नहीं है"),
        ),
        2,
    ),
    Choice(
        "fuse",
        "A fuse blows again and again. What do you do?",
        "फ़्यूज़ बार-बार उड़ रहा है। क्या करेंगे?",
        (
            ("Look for the fault", "ख़राबी ढूँढेंगे"),
            ("Put in a thicker wire", "मोटा तार लगा देंगे"),
            ("Use the line without a fuse", "बिना फ़्यूज़ के चलाएँगे"),
        ),
        0,
    ),
    Choice(
        "shock",
        "Someone is stuck to a live wire. What first?",
        "कोई करंट से चिपक गया है। सबसे पहले क्या?",
        (
            ("Pull them by the hand", "हाथ से खींचेंगे"),
            ("Switch off the power", "बिजली बंद करेंगे"),
            ("Throw water", "पानी डालेंगे"),
        ),
        1,
    ),
    Choice(
        "earth",
        "What is the earth wire for?",
        "अर्थ का तार किस लिए होता है?",
        (
            ("To save power", "बिजली बचाने के लिए"),
            ("To make the motor faster", "मोटर तेज़ चलाने के लिए"),
            ("To protect people when there is a fault", "ख़राबी होने पर लोगों को बचाने के लिए"),
        ),
        2,
    ),
)
DRIVER = (
    Choice(
        "check",
        "What do you check before driving off?",
        "गाड़ी चलाने से पहले क्या जाँचेंगे?",
        (
            ("Only the fuel", "सिर्फ़ डीज़ल"),
            ("Brakes, tyres, lights and mirrors", "ब्रेक, टायर, लाइट और शीशे"),
            ("Only the horn", "सिर्फ़ हॉर्न"),
        ),
        1,
    ),
    Choice(
        "back",
        "You must reverse in the yard and cannot see behind you. What do you do?",
        "यार्ड में गाड़ी पीछे करनी है और पीछे दिखता नहीं। क्या करेंगे?",
        (
            ("Ask someone to guide you from the side", "किसी को बगल में खड़ा करके इशारा लेंगे"),
            ("Use the horn and go", "हॉर्न बजाकर पीछे कर देंगे"),
            ("Reverse fast", "तेज़ी से पीछे करेंगे"),
        ),
        0,
    ),
    Choice(
        "tired",
        "You are getting sleepy on the road. What do you do?",
        "रास्ते में नींद आ रही है। क्या करेंगे?",
        (
            ("Drive faster to arrive soon", "जल्दी पहुँचने के लिए तेज़ चलाएँगे"),
            ("Turn the music up", "गाना तेज़ कर देंगे"),
            ("Stop at a safe place and rest", "सुरक्षित जगह रोककर आराम करेंगे"),
        ),
        2,
    ),
    Choice(
        "load",
        "The load is heavier than the vehicle may carry. What do you do?",
        "माल गाड़ी की तय सीमा से ज़्यादा है। क्या करेंगे?",
        (
            ("Drive slowly", "धीरे चलाएँगे"),
            ("Refuse and tell the supervisor", "मना करेंगे और सुपरवाइज़र को बताएँगे"),
            ("Drive at night", "रात में चलाएँगे"),
        ),
        1,
    ),
)
BY_SKILL = {
    "machine_operator": MACHINE,
    "fitter": FITTER,
    "welder": WELDER,
    "electrician": ELECTRICIAN,
    "driver": DRIVER,
}


def choices_for(skill: str) -> tuple[Choice, ...]:
    return BY_SKILL.get(skill, GENERAL)


OPEN = (TELL, SAFE)
