# Local CBZ tag batches

Run offline with Python 3.11+ on macOS or Linux, using a private directory outside the library.
Install NumPy, Pillow with codecs for your archives, psutil and onnxruntime in the runner environment only.
Use WD ViT v3 with its adjacent selected_tags.csv. The runner checks both hashes.
Keep archives, policy, checkpoints, proposals, logs and backups private. The web server never loads the model.

Use one output directory per library. Pass absolute paths to scheduled jobs.
Set LIB to metadata.db, APP to the existing app.db, OUT to private storage, MODEL to model.onnx and RULES to the calibrated policy JSON.

```sh
python scripts/local_tags_batch.py --library "$LIB" --output "$OUT" --model "$MODEL"
python scripts/local_tags_plan.py --library "$LIB" --output "$OUT" --policy "$RULES" --folder "$OUT/initial"
python scripts/local_tags_stage.py --app "$APP" --library "$LIB" --input "$OUT/initial/plan.jsonl"
```

The first command resumes from validated per-revision scores. Use the same optional `--ids` list on the first two commands for a subset. Each plan needs a fresh folder. Inspect audit.jsonl for support, peak, classification, custom matches and unresolved concepts. Only existing catalogue terms can reach the plan. The plan includes books with zero suggestions.

The policy is private to a library. Version 1 uses model_sha256, labels_sha256 and width matching the runner. Map terms by concept to a zero-based column, threshold, minimum qualifying pages, panel flag and votes by namespace. Map aliases by namespace (empty for unqualified manual terms), then by normalized label to concept. Supply medians as ordered pairs of category tag and reference count. See test/test_local_tags_policy.py for a synthetic example.

After checking the preview, append `--apply "$OUT/before"` to the stage command. It requires a new backup folder when writing. Keep the receipt with its database snapshot. To preview reversal, replace the input argument with `--undo "$OUT/before"` and omit apply. To reverse only untouched inserts, append `--apply "$OUT/before-undo"` to that preview. Reversal keeps the batch history so the next daily run will not reapply it.

After a successful full import, preview additions with

```sh
python scripts/local_tags_daily.py --library "$LIB" --app "$APP" --model "$MODEL" --output "$OUT" --baseline "$OUT/initial/plan.jsonl" --policy "$RULES"
```

Add `--apply` for the scheduled run. Preserve the baseline and daily committed plans. New book ID and UUID pairs qualify once. Changed archives under the same identity require explicit manual reprocessing. Failures return a nonzero status. Check the log before retrying. Keep the original app backup if the process stops after commit but before marking completion. A retry skips existing rows.
