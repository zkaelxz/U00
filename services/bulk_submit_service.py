"""
services/bulk_submit_service.py -- builds the zero-argument callable that submits a
bulk translation (provider batch, bulk Reflect, or the DeepSeek off-peak schedule)
from inside the background job, so the provider call never blocks the request.
"""
from bulk import bulk_reflect
from bulk import bulk_translate
import db
from engine_backends import translate_pipeline
from translate import translation_guide
from services import settings_service


def bulk_submitter(drama_id, drama, engine, engine_name, reflect, novel_reference,
                    glossary_terms, style_guidelines, style_note, locale, style_preset,
                    context_window, context_window_ahead, batch_size, force_retranslate,
                    job_cost_cap_usd, series_id, estimated_usd=None, keep_checked=False):
    """A zero-arg callable that submits the bulk translation (or bulk
    Reflect) batch (same translate_args, context and character names as a
    normal run) and returns the bulk job id. Called inside the job so the provider
    call never blocks the request. Lines are re-read from the DB at submit
    time so each carries its permanent id and current English. estimated_usd
    is recorded on the batch's row: it holds that much of the monthly cap
    until the results are billed. keep_checked goes into translate_args too:
    results land hours later, and a line Checked by then is kept as well."""
    def submit() -> int:
        lines = db.load_line_objects(drama_id)
        if force_retranslate and any(ln.en for ln in lines):
            db.save_line_history_snapshot(drama_id, lines, "before force re-translate")
        if reflect:
            return bulk_reflect.submit_reflect_pipeline(
                drama_id, lines, engine, engine_name,
                {"style_note": style_note, "drama_meta": drama, "novel_reference": novel_reference,
                 "locale": locale, "glossary_terms": glossary_terms,
                 "style_guidelines": style_guidelines, "style_preset": style_preset,
                 "keep_checked": keep_checked},
                batch_size=batch_size, force_retranslate=force_retranslate, keep_checked=keep_checked,
                estimated_usd=estimated_usd)
        if engine_name == "deepseek":
            return bulk_translate.schedule_offpeak_translation(
                drama_id, lines, engine_name, getattr(engine, "model", ""),
                {"style_note": style_note, "locale": locale, "glossary_terms": glossary_terms,
                 "style_guidelines": style_guidelines, "style_preset": style_preset,
                 "context_window": context_window, "cost_cap_usd": job_cost_cap_usd or None,
                 "novel_reference": novel_reference, "batch_size": batch_size,
                 "context_window_ahead": context_window_ahead, "keep_checked": keep_checked,
                 **settings_service.run_options()},
                force_retranslate=force_retranslate, keep_checked=keep_checked)
        character_names = translation_guide.build_speaker_labels(
            db.list_characters_with_series_names(drama_id),
            db.list_series_characters(series_id) if series_id else [])
        context = translate_pipeline.build_translation_context(
            engine, drama, style_note=style_note, novel_reference=novel_reference, locale=locale,
            glossary_terms=glossary_terms, style_guidelines=style_guidelines,
            reasoning=settings_service.reasoning_override(engine_name))
        return bulk_translate.submit_bulk_translation(
            drama_id, lines, engine, engine_name, context,
            translate_args={"glossary_terms": glossary_terms, "style_preset": style_preset,
                            "keep_checked": keep_checked},
            force_retranslate=force_retranslate, keep_checked=keep_checked, context_window=context_window,
            context_window_ahead=context_window_ahead, batch_size=batch_size,
            character_names=character_names, estimated_usd=estimated_usd)
    return submit
