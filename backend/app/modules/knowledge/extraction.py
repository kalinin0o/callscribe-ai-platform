"""LlamaIndex readers + splitter only: no LLM, embeddings or network tokenizer."""
import re
from pathlib import Path
from llama_index.core import Document
from llama_index.core.node_parser import SentenceSplitter
from llama_index.readers.file import PDFReader, DocxReader, FlatReader
from app.modules.knowledge.index_errors import IndexingError


def extract_chunks(path: Path, document: dict, chunk_size: int, overlap: int, max_chars: int, max_chunks: int) -> list[dict]:
    try:
        if document["extension"] == ".pdf":
            extracted = PDFReader(return_full_document=False).load_data(path)
        elif document["extension"] == ".docx":
            extracted = DocxReader().load_data(path)
        else:
            extracted = FlatReader().load_data(path)
        if sum(len(item.text) for item in extracted) > max_chars:
            raise IndexingError("Документ превышает лимит извлекаемого текста")
        # Character budget deliberately avoids downloading a tokenizer vocabulary.
        splitter = SentenceSplitter(chunk_size=chunk_size, chunk_overlap=overlap,
            tokenizer=lambda text: list(text), include_metadata=False, include_prev_next_rel=False,
            chunking_tokenizer_fn=lambda text: re.split(r"(?<=[.!?])(?=\s)", text))
        chunks = []
        for position, item in enumerate(extracted):
            if not item.text.strip():
                continue
            metadata = {"filename": document["filename"], "workspace_id": document["workspace_id"],
                "knowledge_base_id": document["knowledge_base_id"], "document_id": document["_id"]}
            if document["extension"] == ".pdf":
                label = str(item.metadata.get("page_label", position + 1))
                metadata.update(page_number=position + 1, page_label=label)
            nodes = splitter.get_nodes_from_documents([Document(text=item.text)])
            for node in nodes:
                if node.text.strip():
                    chunks.append({"text": node.text, "metadata": metadata, "position": len(chunks)})
                    if len(chunks) > max_chunks:
                        raise IndexingError("Превышен лимит количества чанков документа")
        if not chunks:
            if document["extension"] == ".pdf":
                raise IndexingError("В PDF нет извлекаемого текста. Для сканированного документа требуется OCR")
            raise IndexingError("Документ не содержит текста для индексации")
        return chunks
    except IndexingError:
        raise
    except Exception:
        raise IndexingError("Не удалось извлечь текст документа; проверьте формат, целостность и шифрование") from None
