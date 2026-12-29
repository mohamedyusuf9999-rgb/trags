"""Handwritten synthetic XLIFF fixtures used by the tests.

All texts here are invented for testing.  They contain Arabic, inline tags,
nested groups, vendor metadata, locked units and missing/self-closing targets.
No client fixture text is duplicated in this file.
"""

from __future__ import annotations

XLIFF1_NS = "urn:oasis:names:tc:xliff:document:1.2"
XLIFF2_NS = "urn:oasis:names:tc:xliff:document:2.0"
XLIFF11_NS = "urn:oasis:names:tc:xliff:document:1.1"
SDL_NS = "http://sdl.com/FileTypes/SdlXliff/1.0"
MQ_NS = "MQXliff"
MX_NS = "http://www.memsource.com/mxlf/2.0"

RICH_XLIFF12 = """<?xml version="1.0" encoding="UTF-8"?>
<!-- rich fixture: comments, nested groups, tags, locked and missing targets -->
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="app/strings.xml" source-language="en" target-language="ar" datatype="plaintext" product-name="Demo &amp; Co">
    <header>
      <tool tool-id="trags-tests" tool-name="handwritten fixture"/>
    </header>
    <body>
      <trans-unit id="1" resname="welcome">
        <source>Welcome, {name}! You have %d new messages.</source>
        <target>مرحبًا {name}! لديك %d رسالة جديدة.</target>
      </trans-unit>
      <group id="g1">
        <trans-unit id="2">
          <source>Open <g id="1">Settings</g> and tap <x id="2"/>.</source>
          <target>افتح <g id="1">الإعدادات</g> ثم اضغط <x id="2"/>.</target>
        </trans-unit>
        <group id="g2">
          <trans-unit id="3">
            <source>Tagged only in source <ph id="1">code</ph>.</source>
            <target>وسم في المصدر فقط.</target>
          </trans-unit>
        </group>
      </group>
      <trans-unit id="4" translate="no">
        <source>Locked note</source>
        <target>ملاحظة مقفلة</target>
      </trans-unit>
      <trans-unit id="5">
        <source>Missing target unit.</source>
      </trans-unit>
      <trans-unit id="6">
        <source>Self-closing target unit.</source>
        <target/>
      </trans-unit>
      <trans-unit id="7" approved="yes" state="final">
        <source>Numbers: 1,250 items.</source>
        <target>الأعداد: ١٬٢٥٠ عنصرًا.</target>
      </trans-unit>
    </body>
  </file>
</xliff>
""".encode("utf-8")

XLIFF20 = """<?xml version="1.0" encoding="UTF-8"?>
<xliff xmlns="urn:oasis:names:tc:xliff:document:2.0" version="2.0" srcLang="en" trgLang="ar">
  <file id="f1" original="app.bundle">
    <unit id="u1" name="greeting">
      <segment id="s1" state="initial">
        <source>Hello <pc id="1">world</pc>!</source>
        <target>مرحبًا <pc id="1">بالعالم</pc>!</target>
      </segment>
    </unit>
    <group id="grp">
      <unit id="u2">
        <segment id="s2">
          <source>Save changes before closing.</source>
        </segment>
        <segment id="s3">
          <source>Discard all changes?</source>
          <target/>
        </segment>
      </unit>
      <unit id="u3" translate="no">
        <segment id="s4">
          <source>Brand name</source>
          <target>علامة</target>
        </segment>
      </unit>
    </group>
  </file>
</xliff>
""".encode("utf-8")

XLIFF21 = XLIFF20.replace(b'version="2.0" srcLang', b'version="2.1" srcLang')

SDL_XLIFF12 = """<?xml version="1.0" encoding="utf-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:sdl="http://sdl.com/FileTypes/SdlXliff/1.0">
  <file original="doc.docx" source-language="en-GB" target-language="ar-SA" datatype="x-sdlfilter">
    <body>
      <trans-unit id="tu1">
        <source><mrk mtype="seg" mid="1">First segment.</mrk><mrk mtype="seg" mid="2">Second segment.</mrk></source>
        <target><mrk mtype="seg" mid="1">الفقرة الأولى.</mrk><mrk mtype="seg" mid="2"/></target>
        <sdl:seg-defs><sdl:seg id="1" conf="Translated"/><sdl:seg id="2" conf="Draft"/></sdl:seg-defs>
      </trans-unit>
      <trans-unit id="tu2" translate="no">
        <source>Do not translate</source>
        <target>لا تترجم</target>
      </trans-unit>
    </body>
  </file>
</xliff>
""".encode("utf-8")

MEMOQ_XLIFF12 = """<?xml version="1.0" encoding="utf-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:mq="MQXliff">
  <file original="mq.mqxliff" source-language="en" target-language="ar">
    <body>
      <trans-unit id="1" mq:status="Edited">
        <source>Hello world.</source>
        <target>مرحبا بالعالم.</target>
      </trans-unit>
    </body>
  </file>
</xliff>
""".encode("utf-8")

MEMSOURCE_XLIFF12 = """<?xml version="1.0" encoding="utf-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" xmlns:mx="http://www.memsource.com/mxlf/2.0">
  <file original="mx.mxliff" source-language="en" target-language="ar">
    <body>
      <trans-unit id="1" mx:uid="a1">
        <source>Hello world.</source>
        <target>مرحبا بالعالم.</target>
      </trans-unit>
    </body>
  </file>
</xliff>
""".encode("utf-8")

# Target contains formula / HTML payloads to verify report escaping and
# spreadsheet formula-injection protection.
FORMULA_XLIFF12 = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="payload.xml" source-language="en" target-language="ar" datatype="plaintext">
    <body>
      <trans-unit id="1">
        <source>Run &lt;script&gt;alert(1)&lt;/script&gt; now?</source>
        <target>=SUM(1,2) "quoted" &amp; more</target>
      </trans-unit>
      <trans-unit id="2">
        <source>Contact support@example.com about 3 open tickets.</source>
        <target>تواصل مع support@example.com بشأن ٣ تذاكر مفتوحة.</target>
      </trans-unit>
    </body>
  </file>
</xliff>
""".encode("utf-8")


def decode_and_reencode_external_tag_entity() -> bytes:
    """XML with a DOCTYPE internal subset (must be rejected by the parser)."""
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<!DOCTYPE xliff [<!ENTITY xxe SYSTEM "file:///etc/hosts">]>\n'
        b'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        b"<file><body><trans-unit id=\"1\"><source>&xxe;</source></trans-unit></body></file></xliff>"
    )


NON_UTF8_XLIFF = (
    b'<?xml version="1.0" encoding="windows-1256"?>\n'
    b'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
    b'<file source-language="en" target-language="ar"><body>'
    b'<trans-unit id="1"><source>Hello caf\xe9</source><target>Hello</target></trans-unit>'
    b"</body></file></xliff>"
)

NON_UTF8_WITHOUT_DECL = (
    b'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
    b'<file source-language="en" target-language="ar"><body>'
    b'<trans-unit id="1"><source>Hello caf\xe9</source></trans-unit>'
    b"</body></file></xliff>"
)

XLIFF11 = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.1" xmlns="urn:oasis:names:tc:xliff:document:1.1">
  <file original="old.xml" source-language="en" target-language="ar" datatype="plaintext">
    <body>
      <trans-unit id="1">
        <source>Old format.</source>
        <target>صيغة قديمة.</target>
      </trans-unit>
    </body>
  </file>
</xliff>
""".encode("utf-8")

XLIFF11_NO_NAMESPACE = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.1">
  <file original="old.xml" source-language="en" target-language="ar">
    <body><trans-unit id="1"><source>Old</source></trans-unit></body>
  </file>
</xliff>
""".encode("utf-8")

XLIFF22 = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="2.2" xmlns="urn:oasis:names:tc:xliff:document:2.0" srcLang="en" trgLang="ar">
  <file id="f1"><unit id="u1"><segment id="s1"><source>Future</source></segment></unit></file>
</xliff>
""".encode("utf-8")

UNKNOWN_NAMESPACE = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:example:not-xliff">
  <file><body><trans-unit id="1"><source>Hi</source></trans-unit></body></file>
</xliff>
""".encode("utf-8")

NOT_XLIFF_ROOT = """<?xml version="1.0" encoding="UTF-8"?>
<document><p>Hello</p></document>
""".encode("utf-8")

MALFORMED_XML = b'<?xml version="1.0" encoding="UTF-8"?><xliff version="1.2"><file><body><trans-unit id="1"><source>Broken'

NO_UNITS_XLIFF = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="empty.xml" source-language="en" target-language="ar"><body></body></file>
</xliff>
""".encode("utf-8")

UNKNOWN_INLINE_XLIFF = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="unknown.xml" source-language="en" target-language="ar"><body>
    <trans-unit id="1"><source>Hello <bpt id="1">[b]</bpt>world<ept id="1">[/b]</ept></source><target>مرحبا <bpt id="1">[b]</bpt>بالعالم<ept id="1">[/b]</ept></target></trans-unit>
  </body></file>
</xliff>
""".encode("utf-8")

UNKNOWN_INLINE_ELEMENT_XLIFF = """<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="unknown.xml" source-language="en" target-language="ar"><body>
    <trans-unit id="1"><source>Hello <span>world</span></source><target>مرحبا <span>بالعالم</span></target></trans-unit>
  </body></file>
</xliff>
""".encode("utf-8")


def make_xliff12(units: str, *, file_attrs: str = "", root_extra: str = "") -> bytes:
    """Build a small standard XLIFF 1.2 document around ``units`` XML."""
    text = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2" %s>\n'
        '  <file original="test.xml" source-language="en" target-language="ar" datatype="plaintext" %s>\n'
        "    <body>\n%s\n    </body>\n  </file>\n</xliff>\n" % (root_extra, file_attrs, units)
    )
    return text.encode("utf-8")
