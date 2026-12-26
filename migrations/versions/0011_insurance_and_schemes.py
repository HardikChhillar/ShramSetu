"""insurance and schemes"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

# Starting texts and rules, UNVERIFIED: written from public pages in December 2026. No worker sees
# them before an admin has compared each one with its official page.
EMPTY = {
    "min_age": None,
    "max_age": None,
    "max_wage": None,
    "home_states": [],
    "work_states": [],
    "skills": [],
    "asks": [],
    "status": "UNVERIFIED",
    "version": 1,
}
SCHEMES: list[dict[str, object]] = [
    {
        "name_en": "ESIC medical care",
        "name_hi": "ESIC इलाज",
        "help_en": "Treatment at ESIC hospitals for you and your family, and money while you are ill or "
        "hurt at work. Your payslip shows whether you are a member.",
        "help_hi": "आपका और आपके परिवार का ESIC अस्पताल में इलाज, और बीमारी या काम पर चोट के समय पैसा। "
        "आप सदस्य हैं या नहीं, यह वेतन पर्ची में दिखता है।",
        "papers_en": "ESIC number (ask our staff)\nIdentity card\nFamily photo for the ESIC card",
        "papers_hi": "ESIC नंबर (हमारे कर्मचारी से पूछें)\nपहचान पत्र\nESIC कार्ड के लिए परिवार की फ़ोटो",
        "source_url": "https://www.esic.gov.in/",
        "max_wage": 21000,
    },
    {
        "name_en": "Ayushman Bharat PM-JAY",
        "name_hi": "आयुष्मान भारत PM-JAY",
        "help_en": "Hospital treatment up to 5 lakh rupees a year for a family. Only for families on the "
        "government list: look for your name on the official page or call 14555.",
        "help_hi": "परिवार के लिए साल में 5 लाख रुपये तक अस्पताल में इलाज। सिर्फ़ सरकारी सूची वाले परिवारों "
        "के लिए: सरकारी पेज पर अपना नाम देखें या 14555 पर फ़ोन करें।",
        "papers_en": "Aadhaar card\nRation card or family ID",
        "papers_hi": "आधार कार्ड\nराशन कार्ड या परिवार पहचान पत्र",
        "source_url": "https://beneficiary.nha.gov.in/",
        "asks": ["RATION"],
    },
    {
        "name_en": "PM Suraksha Bima (accident insurance)",
        "name_hi": "प्रधानमंत्री सुरक्षा बीमा (दुर्घटना बीमा)",
        "help_en": "Insurance for death or disability by accident, up to 2 lakh rupees. Your bank takes "
        "about 20 rupees a year from your account.",
        "help_hi": "दुर्घटना में मौत या अपंगता पर 2 लाख रुपये तक का बीमा। आपका बैंक साल में करीब 20 रुपये "
        "आपके खाते से लेता है।",
        "papers_en": "Bank or post office account\nAadhaar card",
        "papers_hi": "बैंक या डाकघर खाता\nआधार कार्ड",
        "source_url": "https://www.pib.gov.in/PressReleasePage.aspx?PRID=2259251",
        "min_age": 18,
        "max_age": 70,
        "asks": ["BANK"],
    },
    {
        "name_en": "PM Jeevan Jyoti Bima (life insurance)",
        "name_hi": "प्रधानमंत्री जीवन ज्योति बीमा (जीवन बीमा)",
        "help_en": "Your family gets 2 lakh rupees if you die for any reason. Your bank takes about 436 "
        "rupees a year from your account.",
        "help_hi": "किसी भी कारण से मौत होने पर परिवार को 2 लाख रुपये। आपका बैंक साल में करीब 436 रुपये "
        "आपके खाते से लेता है।",
        "papers_en": "Bank or post office account\nAadhaar card\nName of the person who gets the money",
        "papers_hi": "बैंक या डाकघर खाता\nआधार कार्ड\nपैसा पाने वाले का नाम",
        "source_url": "https://myscheme.gov.in/schemes/pmjjby",
        "min_age": 18,
        "max_age": 50,
        "asks": ["BANK"],
    },
    {
        "name_en": "Atal Pension Yojana",
        "name_hi": "अटल पेंशन योजना",
        "help_en": "You save each month at your bank and get a pension after 60. Not for people who have "
        "ever paid income tax.",
        "help_hi": "आप हर महीने बैंक में बचत करते हैं और 60 की उम्र के बाद पेंशन मिलती है। जिसने कभी आयकर "
        "दिया हो, उसके लिए नहीं।",
        "papers_en": "Bank or post office account\nAadhaar card\nMobile number",
        "papers_hi": "बैंक या डाकघर खाता\nआधार कार्ड\nमोबाइल नंबर",
        "source_url": "https://myscheme.gov.in/schemes/apy",
        "min_age": 18,
        "max_age": 40,
        "asks": ["BANK", "TAX"],
    },
    {
        "name_en": "One Nation One Ration Card",
        "name_hi": "एक देश एक राशन कार्ड",
        "help_en": "With the ration card from your village you can take your grain at a ration shop near "
        "your work. You do not need a new card.",
        "help_hi": "गाँव के राशन कार्ड से आप काम की जगह के पास की राशन दुकान से अपना अनाज ले सकते हैं। नया "
        "कार्ड नहीं चाहिए।",
        "papers_en": "Ration card number or Aadhaar number",
        "papers_hi": "राशन कार्ड नंबर या आधार नंबर",
        "source_url": "https://myscheme.gov.in/schemes/onorc",
        "asks": ["RATION"],
    },
    {
        "name_en": "Rajasthan MAA Yojana (health)",
        "name_hi": "राजस्थान मा योजना (इलाज)",
        "help_en": "Hospital treatment up to 25 lakh rupees a year for families living in Rajasthan. Free "
        "for listed families; others pay the government a yearly amount.",
        "help_hi": "राजस्थान में रहने वाले परिवारों के लिए साल में 25 लाख रुपये तक इलाज। सूची वाले परिवारों के "
        "लिए मुफ़्त; दूसरे परिवार सरकार को साल में एक रकम देते हैं।",
        "papers_en": "Jan Aadhaar card of the family\nAadhaar card",
        "papers_hi": "परिवार का जन आधार कार्ड\nआधार कार्ड",
        "source_url": "https://web.umang.gov.in/landing/scheme/detail/maayr.html",
        "home_states": ["Rajasthan"],
        "asks": ["JAN_AADHAAR"],
    },
    {
        "name_en": "Chirayu Ayushman Haryana (health)",
        "name_hi": "चिरायु आयुष्मान हरियाणा (इलाज)",
        "help_en": "Hospital treatment up to 5 lakh rupees a year for families of Haryana. It depends on "
        "the family income written in the Family ID.",
        "help_hi": "हरियाणा के परिवारों के लिए साल में 5 लाख रुपये तक इलाज। यह परिवार पहचान पत्र में लिखी आय "
        "पर निर्भर है।",
        "papers_en": "Family ID (Parivar Pehchan Patra)",
        "papers_hi": "परिवार पहचान पत्र",
        "source_url": "https://ayushmanbharat.haryana.gov.in/",
        "home_states": ["Haryana"],
        "asks": ["FAMILY_ID"],
    },
    {
        "name_en": "Haryana Labour Welfare Fund",
        "name_hi": "हरियाणा श्रम कल्याण कोष",
        "help_en": "Help with school costs, marriage, spectacles or disability for workers in Haryana who "
        "pay into the fund. Each kind of help has its own rules.",
        "help_hi": "हरियाणा में काम करने वाले और कोष में पैसा देने वाले कामगारों को पढ़ाई, शादी, चश्मे या "
        "अपंगता में मदद। हर मदद की अपनी शर्तें हैं।",
        "papers_en": "Aadhaar card\nPhoto\nFamily ID (Parivar Pehchan Patra)\nPayslip",
        "papers_hi": "आधार कार्ड\nफ़ोटो\nपरिवार पहचान पत्र\nवेतन पर्ची",
        "source_url": "https://hrylabour.gov.in/content/cms/MTU",
        "max_wage": 25000,
        "work_states": ["Haryana"],
        "asks": ["FAMILY_ID"],
    },
]


def upgrade() -> None:
    op.create_table(
        "insurance_policy",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("area_id", sa.Integer(), nullable=True),
        sa.Column("industry_id", sa.Integer(), nullable=True),
        sa.Column("worker_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("insurer", sa.String(length=120), nullable=False),
        sa.Column("number", sa.String(length=40), nullable=False),
        sa.Column("claim_phone", sa.String(length=20), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date(), nullable=False),
        sa.Column("stopped", sa.Boolean(), nullable=False),
        sa.Column("renews_id", sa.Integer(), nullable=True),
        sa.Column("alerted", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('COMPENSATION', 'ACCIDENT', 'HEALTH', 'LIFE', 'OTHER')",
            name=op.f("ck_insurance_policy_kind"),
        ),
        sa.CheckConstraint(
            "(area_id IS NULL) = (industry_id IS NULL AND worker_id IS NULL)",
            name=op.f("ck_insurance_policy_area"),
        ),
        sa.CheckConstraint("alerted IN (30, 7)", name=op.f("ck_insurance_policy_alerted")),
        sa.CheckConstraint(
            "industry_id IS NULL OR worker_id IS NULL", name=op.f("ck_insurance_policy_covers")
        ),
        sa.CheckConstraint("valid_to >= valid_from", name=op.f("ck_insurance_policy_period")),
        sa.ForeignKeyConstraint(["area_id"], ["area.id"], name=op.f("fk_insurance_policy_area_id")),
        sa.ForeignKeyConstraint(
            ["industry_id"], ["industry.id"], name=op.f("fk_insurance_policy_industry_id")
        ),
        sa.ForeignKeyConstraint(
            ["renews_id"], ["insurance_policy.id"], name=op.f("fk_insurance_policy_renews_id")
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"], ["worker.id"], name=op.f("fk_insurance_policy_worker_id")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insurance_policy")),
        sa.UniqueConstraint("renews_id", name=op.f("uq_insurance_policy_renews_id")),
    )
    op.create_index("ix_insurance_policy_area_id", "insurance_policy", ["area_id"], unique=False)
    op.create_index(
        "ix_insurance_policy_industry_id", "insurance_policy", ["industry_id"], unique=False
    )
    op.create_index("ix_insurance_policy_valid_to", "insurance_policy", ["valid_to"], unique=False)
    op.create_index(
        "ix_insurance_policy_worker_id", "insurance_policy", ["worker_id"], unique=False
    )
    op.create_index(
        "uq_insurance_policy_period",
        "insurance_policy",
        [
            sa.literal_column("upper(number)"),
            sa.literal_column("coalesce(industry_id, 0)"),
            sa.literal_column("coalesce(worker_id, 0)"),
            "valid_from",
        ],
        unique=True,
    )
    table = op.create_table(
        "scheme",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name_en", sa.String(length=120), nullable=False),
        sa.Column("name_hi", sa.String(length=120), nullable=False),
        sa.Column("help_en", sa.String(length=600), nullable=False),
        sa.Column("help_hi", sa.String(length=600), nullable=False),
        sa.Column("papers_en", sa.String(length=600), nullable=False),
        sa.Column("papers_hi", sa.String(length=600), nullable=False),
        sa.Column("source_url", sa.String(length=500), nullable=False),
        sa.Column("min_age", sa.Integer(), nullable=True),
        sa.Column("max_age", sa.Integer(), nullable=True),
        sa.Column("max_wage", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("home_states", postgresql.ARRAY(sa.String(length=60)), nullable=False),
        sa.Column("work_states", postgresql.ARRAY(sa.String(length=60)), nullable=False),
        sa.Column("skills", postgresql.ARRAY(sa.String(length=40)), nullable=False),
        sa.Column("asks", postgresql.ARRAY(sa.String(length=16)), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("checked_by", sa.Integer(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(status = 'VERIFIED') <= (checked_at IS NOT NULL)", name=op.f("ck_scheme_checked")
        ),
        sa.CheckConstraint(
            "status IN ('UNVERIFIED', 'VERIFIED', 'STOPPED')", name=op.f("ck_scheme_status")
        ),
        sa.CheckConstraint(
            "(checked_by IS NULL) = (checked_at IS NULL)", name=op.f("ck_scheme_checker")
        ),
        sa.CheckConstraint("max_age >= min_age", name=op.f("ck_scheme_ages")),
        sa.CheckConstraint("max_wage > 0", name=op.f("ck_scheme_max_wage")),
        sa.ForeignKeyConstraint(
            ["checked_by"], ["user_account.id"], name=op.f("fk_scheme_checked_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scheme")),
    )
    op.create_index("uq_scheme_name", "scheme", [sa.literal_column("lower(name_en)")], unique=True)
    op.bulk_insert(table, [EMPTY | row for row in SCHEMES])


def downgrade() -> None:
    op.drop_index("uq_scheme_name", table_name="scheme")
    op.drop_table("scheme")
    op.drop_index("uq_insurance_policy_period", table_name="insurance_policy")
    op.drop_index("ix_insurance_policy_worker_id", table_name="insurance_policy")
    op.drop_index("ix_insurance_policy_valid_to", table_name="insurance_policy")
    op.drop_index("ix_insurance_policy_industry_id", table_name="insurance_policy")
    op.drop_index("ix_insurance_policy_area_id", table_name="insurance_policy")
    op.drop_table("insurance_policy")
