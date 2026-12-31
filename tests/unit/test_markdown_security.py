from __future__ import annotations

from pdf_recognition_engine.markdown import render_markdown


def test_untrusted_document_text_is_escaped_in_markdown() -> None:
    document = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {
                        "type": "paragraph",
                        "text": "<script>alert('document text')</script>",
                        "reading_order": 1,
                    },
                    {
                        "type": "table",
                        "reading_order": 2,
                        "table": {
                            "row_count": 1,
                            "column_count": 1,
                            "cells": [
                                {"row_index": 0, "column_index": 0, "text": "<b>cell</b>"}
                            ],
                        },
                    },
                ],
            }
        ]
    }

    markdown = render_markdown(document)

    assert "<script>" not in markdown
    assert "&lt;script&gt;alert('document text')&lt;/script&gt;" in markdown
    assert "&lt;b&gt;cell&lt;/b&gt;" in markdown
