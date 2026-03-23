export interface InvoiceField {
  value: string;
  confidence: number;
}

export interface ExtractedData {
  fournisseur: InvoiceField;
  date_facture: InvoiceField;
  numero_facture: InvoiceField;
  sous_total: InvoiceField;
  tps: InvoiceField;
  tvq: InvoiceField;
  total: InvoiceField;
  devise: InvoiceField;
  categorie_comptable: InvoiceField;
  methode_de_payement: InvoiceField;
  dernier_4_chif_num_carte: InvoiceField;
}

export type DocumentType = 'facture' | 'releve_bancaire';

export type ProcessingStatus = 
  | 'idle' 
  | 'uploading' 
  | 'preprocessing' 
  | 'ocr' 
  | 'extracting' 
  | 'completed' 
  | 'error';