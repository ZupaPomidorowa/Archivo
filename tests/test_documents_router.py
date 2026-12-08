from app.api.routers.documents import content_disposition


def test_content_disposition_has_ascii_fallback_and_utf8_name():
    header = content_disposition("inline", 'Faktura "März" 2026.pdf')
    assert header == (
        'inline; filename="Faktura _M_rz_ 2026.pdf"; '
        "filename*=UTF-8''Faktura%20%22M%C3%A4rz%22%202026.pdf"
    )


def test_content_disposition_never_produces_an_empty_name():
    assert content_disposition("attachment", "").startswith('attachment; filename="document"')
