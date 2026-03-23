import React, { useState, useRef, useEffect } from 'react';
import { Upload, FileText, DollarSign, X, CheckCircle, AlertCircle, Loader2, ChevronLeft, ChevronRight, Save, LogOut, Plus, Minus, ChevronDown, ChevronUp, Download } from 'lucide-react';
import { api, handleApiError } from '../utils/api';

const styles = `
  @keyframes scale-in {
    from {
      transform: scale(0);
      opacity: 0;
    }
    to {
      transform: scale(1);
      opacity: 1;
    }
  }
  
  @keyframes check-in {
    from {
      transform: scale(0) rotate(-45deg);
      opacity: 0;
    }
    to {
      transform: scale(1) rotate(0deg);
      opacity: 1;
    }
  }
  
  @keyframes fade-in {
    from {
      opacity: 0;
      transform: translateY(10px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }

  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }
`;

interface PagePreview {
  id: string;
  fileId: string;
  fileName: string;
  pageNumber: number;
  totalPagesInFile: number;
  previewUrl: string;
  file?: File;
}

interface InvoiceField {
  value: string;
  confidence: number;
}

interface ExtractedData {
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

type DocumentType = 'facture' | 'releve_bancaire';
type ProcessingStatus = 'idle' | 'processing' | 'completed' | 'error';
type BankName = 'Banque Nationale'| 'Banque TD' | 'Banque DESJARDINS' | 'Banque BRC' | 'Autre';
type BankStatementStep = 'upload' | 'download' | 'edit' | 'confirm' | 'saved';

const MAX_PAGES = 50;

interface InvoiceAnalyzerProps {
  onLogout: () => void;
}

export default function InvoiceAnalyzer({ onLogout }: InvoiceAnalyzerProps) {
  const [pages, setPages] = useState<PagePreview[]>([]);
  const [totalPages, setTotalPages] = useState(0);
  const [currentPreviewIndex, setCurrentPreviewIndex] = useState(0);
  const [docType, setDocType] = useState<DocumentType>('facture');
  const [aiMode, setAiMode] = useState(false);
  const [bankName, setBankName] = useState<BankName>('Banque Nationale');
  const [status, setStatus] = useState<ProcessingStatus>('idle');
  const [Progress, setProgress] = useState(0);
  const [extractedInvoices, setExtractedInvoices] = useState<ExtractedData[]>([]);
  const [editedInvoices, setEditedInvoices] = useState<ExtractedData[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [cacheId, setCacheId] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [editedExcelFile, setEditedExcelFile] = useState<File | null>(null);
  const [bankStatementStep, setBankStatementStep] = useState<BankStatementStep>('upload');
  const [saveSuccess, setSaveSuccess] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const [isProcessingFiles, setIsProcessingFiles] = useState(false);
  const [zoom, setZoom] = useState(100);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const excelInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const script = document.createElement('script');
    script.src = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.min.js';
    script.async = true;
    script.onload = () => {
      // @ts-ignore
      if (window.pdfjsLib) {
        // @ts-ignore
        window.pdfjsLib.GlobalWorkerOptions.workerSrc = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
      }
    };
    document.body.appendChild(script);

    return () => {
      document.body.removeChild(script);
    };
  }, []);

  const getTodayDate = () => {
    const today = new Date();
    const year = today.getFullYear();
    const month = String(today.getMonth() + 1).padStart(2, '0');
    const day = String(today.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
  };

  const getPageCounterColor = () => {
    if (totalPages <= 35) return 'text-green-600';
    if (totalPages <= 45) return 'text-yellow-600';
    return 'text-red-600';
  };

  const handleZoomIn = () => {
    setZoom(prev => Math.min(300, prev + 10));
  };

  const handleZoomOut = () => {
    setZoom(prev => Math.max(100, prev - 10));
  };

  const countPdfPages = async (file: File): Promise<number> => {
    try {
      // @ts-ignore
      const pdfjsLib = window.pdfjsLib;
      if (!pdfjsLib) {
        throw new Error('PDF.js not loaded');
      }
      
      const arrayBuffer = await file.arrayBuffer();
      const pdf = await pdfjsLib.getDocument({ data: arrayBuffer }).promise;
      return pdf.numPages;
    } catch (err) {
      console.error('Failed to count PDF pages:', err);
      throw new Error(`Impossible de lire ${file.name}`);
    }
  };

  const generatePdfPreview = async (file: File, pageNum: number): Promise<{ previewUrl: string; pngFile: File }> => {
    try {
      // @ts-ignore
      const pdfjsLib = window.pdfjsLib;
      if (!pdfjsLib) {
        throw new Error('PDF.js not loaded');
      }
      
      const arrayBuffer = await file.arrayBuffer();
      const pdf = await pdfjsLib.getDocument({ data: arrayBuffer }).promise;
      const page = await pdf.getPage(pageNum);
      
      const viewport = page.getViewport({ scale: 1.5 });
      const canvas = document.createElement('canvas');
      const context = canvas.getContext('2d');
      
      canvas.width = viewport.width;
      canvas.height = viewport.height;
      
      await page.render({
        canvasContext: context,
        viewport: viewport
      }).promise;
      
      const dataUrl = canvas.toDataURL('image/png');
      
      // Convert canvas to PNG File object
      const blob = await new Promise<Blob>((resolve) => {
        canvas.toBlob((blob) => resolve(blob!), 'image/png');
      });
      
      const pngFileName = `${file.name.replace('.pdf', '')}_page${pageNum}.png`;
      const pngFile = new File([blob], pngFileName, { type: 'image/png' });
      
      return { previewUrl: dataUrl, pngFile };
    } catch (err) {
      console.error('Failed to generate PDF preview:', err);
      throw err;
    }
  };

  const generateImagePreview = (file: File): Promise<string> => {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = (e) => resolve(e.target?.result as string);
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  };

  const processFiles = async (files: File[]) => {
    setIsProcessingFiles(true);
    setError(null);
    
    try {
      const newPages: PagePreview[] = [];
      let runningTotal = totalPages;
      let rejectedFiles = 0;

      for (const file of files) {
        const fileName = file.name.toLowerCase();
        const isImage = fileName.endsWith('.png') || fileName.endsWith('.jpg') || fileName.endsWith('.jpeg');
        const isPdf = fileName.endsWith('.pdf');

        if (docType === 'facture') {
          if (!isPdf && !isImage) continue;
        } else {
          if (!isPdf) continue;
        }

        let pageCount = 1;
        if (isPdf) {
          pageCount = await countPdfPages(file);
        }

        if (runningTotal + pageCount > MAX_PAGES) {
          rejectedFiles++;
          continue;
        }

        const fileId = `${file.name}-${Date.now()}`;
        
        if (isPdf) {
          // For invoices, convert PDF pages to PNG files
          if (docType === 'facture') {
            for (let i = 1; i <= pageCount; i++) {
              const { previewUrl, pngFile } = await generatePdfPreview(file, i);
              newPages.push({
                id: `${fileId}-page-${i}`,
                fileId,
                fileName: file.name,
                pageNumber: i,
                totalPagesInFile: pageCount,
                previewUrl,
                file: pngFile  // Use the PNG file instead of original PDF
              });
            }
          } else {
            // For bank statements, keep original PDF file
            for (let i = 1; i <= pageCount; i++) {
              const { previewUrl } = await generatePdfPreview(file, i);
              newPages.push({
                id: `${fileId}-page-${i}`,
                fileId,
                fileName: file.name,
                pageNumber: i,
                totalPagesInFile: pageCount,
                previewUrl,
                file  // Keep original PDF file for banks
              });
            }
          }
        } 
        else {
          const previewUrl = await generateImagePreview(file);
          newPages.push({
            id: `${fileId}-page-1`,
            fileId,
            fileName: file.name,
            pageNumber: 1,
            totalPagesInFile: 1,
            previewUrl,
            file
          });
        }

        runningTotal += pageCount;
      }

      if (rejectedFiles > 0) {
        setError(`${rejectedFiles} fichier${rejectedFiles > 1 ? 's' : ''} rejeté${rejectedFiles > 1 ? 's' : ''} - limite de ${MAX_PAGES} pages dépassée`);
        setTimeout(() => setError(null), 5000);
      }

      setPages([...pages, ...newPages]);
      setTotalPages(runningTotal);
      
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Erreur lors du traitement des fichiers';
      setError(errorMessage);
      setTimeout(() => setError(null), 5000);
    } finally {
      setIsProcessingFiles(false);
    }
  };

  const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const selectedFiles = Array.from(e.target.files || []);
    if (selectedFiles.length === 0) return;
    await processFiles(selectedFiles);
  };

  const handleFieldEdit = (invoiceIndex: number, fieldKey: string, newValue: string) => {
    const updated = [...editedInvoices];
    updated[invoiceIndex] = {
      ...updated[invoiceIndex],
      [fieldKey]: {
        ...updated[invoiceIndex][fieldKey as keyof ExtractedData],
        value: newValue
      }
    };
    setEditedInvoices(updated);
  };

  const handleDrop = async (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);

    const droppedFiles = Array.from(e.dataTransfer.files);
    if (droppedFiles.length === 0) return;
    await processFiles(droppedFiles);
  };

  const deletePage = (pageId: string) => {
    const updatedPages = pages.filter(p => p.id !== pageId);
    setPages(updatedPages);
    setTotalPages(updatedPages.length);
    
    if (currentPreviewIndex >= updatedPages.length && updatedPages.length > 0) {
      setCurrentPreviewIndex(updatedPages.length - 1);
    }
  };

  const handleExcelFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const selectedFile = e.target.files?.[0];
    if (!selectedFile) return;

    const fileName = selectedFile.name.toLowerCase();
    if (!fileName.endsWith('.xlsx') && !fileName.endsWith('.xls')) {
      setError('Veuillez téléverser un fichier Excel (.xlsx ou .xls)');
      setTimeout(() => setError(null), 5000);
      return;
    }

    setEditedExcelFile(selectedFile);
    setBankStatementStep('confirm');
    setError(null);
  };

  const handleAnalyze = async () => {
    if (pages.length === 0) return;

    window.scrollTo(0, 0);
    
    setStatus('processing');
    setProgress(0);
    setError(null);
    setExtractedInvoices([]);
    setEditedInvoices([]);
    setCacheId(null);
    setSaveSuccess(false);

    try {
      if (docType === 'facture') {
        // Send all pages as individual files
        const pageFiles = pages.map(page => page.file).filter(file => file !== undefined);
        
        // Call invoice analysis API with multiple files
        const response = await api.invoices.analyzeInvoices(pageFiles);
        
        if (!response.ok) {
          throw new Error(await handleApiError(response));
        }

        setStatus('processing');

        // Handle SSE stream
        const reader = response.body?.getReader();
        const decoder = new TextDecoder();

        if (!reader) {
          throw new Error('No response stream available');
        }

        let buffer = '';
        let finalResult = null;
        
        while (true) {
          const { done, value } = await reader.read();
          
          if (done) break;
          
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() || '';

          for (const line of lines) {
            if (!line.trim() || !line.startsWith('data: ')) continue;
            
            try {
              const parsed = JSON.parse(line.substring(6));
              
              // Check if this is the final result
              if (parsed.status === 'completed' && parsed.data) {
                finalResult = parsed;
              }
               else if (parsed.status && parsed.progress !== undefined) {
                // Progress update
                console.log('Progress update:', parsed.progress, parsed.status);
                setStatus(parsed.status as ProcessingStatus);
                setProgress(parsed.progress);
              }
            } catch (e) {
              console.error('Failed to parse SSE line:', line, e);
            }
          }
        }

        if (!finalResult) {
          throw new Error('No result received from server');
        }

        if (finalResult.status === 'error') {
          throw new Error(finalResult.error || 'Erreur lors du traitement');
        }

        const invoicesData = finalResult.data;

        if (Array.isArray(invoicesData) && invoicesData.length > 0) {
          setExtractedInvoices(invoicesData);
          setEditedInvoices(JSON.parse(JSON.stringify(invoicesData)));
        } else {
          throw new Error('No invoice data received');
        }
        setStatus('completed');
        setProgress(100);
        
      } else {
        // Bank statement analysis - extract unique PDF files
        const file = pages[0]?.file;

        if (!file) {
          throw new Error('Aucun fichier à analyser');
        }        
        // Call bank statement analysis API
        const response = await api.bankStatements.analyzeBanks(file, aiMode);
        
        if (!response.ok) {
          throw new Error(await handleApiError(response));
        }
        setStatus('processing');

        // Handle SSE stream for bank statements
        const reader = response.body?.getReader();
        const decoder = new TextDecoder();

        if (!reader) {
          throw new Error('No response stream available');
        }

        let buffer = '';
        let finalResult = null;
        
        while (true) {
          const { done, value } = await reader.read();
          
          if (done) break;
          
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() || '';

          for (const line of lines) {
            if (!line.trim() || !line.startsWith('data: ')) continue;
            
            try {
              const parsed = JSON.parse(line.substring(6));
              
              // Check if this is the final result
              if (parsed.status === 'completed' && parsed.data) {
                finalResult = parsed;
              } else if (parsed.status && parsed.progress !== undefined) {
                // Progress update
                setStatus(parsed.status as ProcessingStatus);
                setProgress(parsed.progress);
              }
            } catch (e) {
              console.error('Failed to parse SSE line:', line, e);
            }
          }
        }

        if (!finalResult) {
          throw new Error('No result received from server');
        }

        if (finalResult.status === 'error') {
          throw new Error(finalResult.error || 'Erreur lors du traitement');
        }

        const cacheIdFromResult = finalResult.data?.cache_id;
        if (cacheIdFromResult) {
          setCacheId(cacheIdFromResult);
          setBankStatementStep('download');
        }

        setStatus('completed');
        setProgress(100);
      }
      
    } catch (err) {
      setStatus('error');
      const errorMessage = err instanceof Error ? err.message : 'Erreur lors de l\'analyse';
      setError(errorMessage);
      setTimeout(() => setError(null), 5000);
    }
  };

  const handleDownloadExcel = async () => {
    if (!cacheId || !pages[0]?.file) return;

    setError(null);

    try {
      const response = await api.bankStatements.downloadExcel(cacheId);
      
      if (!response.ok) {
        const errorMsg = await handleApiError(response);
        throw new Error(errorMsg);
      }

      const blob = await response.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      
      const originalFileName = pages[0].file.name.replace('.pdf', '');
      const todayDate = getTodayDate();
      const downloadFileName = `${originalFileName}_${todayDate}.xlsx`;
      
      a.download = downloadFileName;
      document.body.appendChild(a);
      a.click();
      window.URL.revokeObjectURL(url);
      document.body.removeChild(a);
      
      setBankStatementStep('edit');
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Erreur lors du téléchargement';
      setError(errorMessage);
      setTimeout(() => setError(null), 5000);
    }
  };

  const handleSaveBankStatement = async () => {
    if (!editedExcelFile) return;

    setIsSaving(true);
    setSaveSuccess(false);
    setError(null);

    try {
      const response = await api.bankStatements.save(editedExcelFile, bankName);
      
      if (!response.ok) {
        const errorMsg = await handleApiError(response);
        throw new Error(errorMsg);
      }

      const data = await response.json();
      console.log('Bank statement saved:', data);

      setSaveSuccess(true);
      setBankStatementStep('saved');
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Erreur lors de la sauvegarde';
      setError(errorMessage);
      setTimeout(() => setError(null), 5000);
    } finally {
      setIsSaving(false);
    }
  };

  const handleSaveInvoices = async () => {
    if (editedInvoices.length === 0) return;

    setIsSaving(true);
    setSaveSuccess(false);
    setError(null);

    try {
      const response = await api.invoices.save(editedInvoices);
      
      if (!response.ok) {
        const errorMsg = await handleApiError(response);
        throw new Error(errorMsg);
      }

      const data = await response.json();
      console.log('Invoices saved:', data);
      
      setSaveSuccess(true);
    } catch (err) {
      const errorMessage = err instanceof Error ? err.message : 'Erreur lors de la sauvegarde';
      setError(errorMessage);
      setTimeout(() => setError(null), 5000);
    } finally {
      setIsSaving(false);
    }
  };

  const resetUpload = () => {
    setPages([]);
    setTotalPages(0);
    setCurrentPreviewIndex(0);
    setStatus('idle');
    setProgress(0);
    setExtractedInvoices([]);
    setEditedInvoices([]);
    setCacheId(null);
    setSaveSuccess(false);
    setError(null);
    setZoom(100);
    setEditedExcelFile(null);
    setBankStatementStep('upload');
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
    if (excelInputRef.current) {
      excelInputRef.current.value = '';
    }
  };

  const getConfidenceColor = (confidence: number) => {
    if (confidence >= 0.8) return 'text-green-600 bg-green-50 border-green-200';
    if (confidence >= 0.6) return 'text-yellow-600 bg-yellow-50 border-yellow-200';
    return 'text-red-600 bg-red-50 border-red-200';
  };

  const handleLogout = async () => {
    try {
      await api.auth.logout();
      onLogout();
    } catch (err) {
      console.error('Logout error:', err);
      onLogout();
    }
  };

  return (
    <div className="min-h-screen bg-gray-50">
      <style>{styles}</style>
      
      {/* Header */}
      <header className="bg-white border-b border-gray-200 px-6 py-4 sticky top-0 z-50 shadow-sm">
        <div className="max-w-7xl mx-auto flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 bg-orange-600 rounded-lg flex items-center justify-center">
              <FileText className="w-6 h-6 text-white" />
            </div>
            <div>
              <h1 className="text-2xl font-bold text-gray-900">Protaxdoc</h1>
              <p className="text-xs text-gray-500">Analyseur de documents</p>
            </div>
          </div>
          <button
            onClick={handleLogout}
            className="flex items-center gap-2 px-4 py-2 text-gray-700 hover:bg-gray-100 rounded-lg transition"
          >
            <LogOut className="w-4 h-4" />
            <span className="text-sm font-medium">Déconnexion</span>
          </button>
        </div>
      </header>

      <div className="max-w-7xl mx-auto p-6">
        {/* Document Type Control Bar*/}
        <div className="bg-transparent p-4 mb-6">
          <div className="flex flex-wrap items-center gap-4">
            <div className="flex items-center gap-3">
              <label className="text-sm font-medium text-gray-700">Sélectionnez votre type de document:</label>
              <div className="flex gap-2">
                <button
                  onClick={() => {
                    setDocType('facture');
                    resetUpload();
                  }}
                  className={`flex items-center gap-2 py-2 px-4 rounded-lg border-2 transition text-sm font-medium ${
                    docType === 'facture'
                      ? 'border-orange-600 bg-orange-50 text-orange-700'
                      : 'border-gray-300 text-gray-700 hover:border-gray-400'
                  }`}
                >
                  <FileText className="w-4 h-4" />
                  Facture
                </button>
                <button
                  onClick={() => {
                    setDocType('releve_bancaire');
                    resetUpload();
                  }}
                  className={`flex items-center gap-2 py-2 px-4 rounded-lg border-2 transition text-sm font-medium ${
                    docType === 'releve_bancaire'
                      ? 'border-orange-600 bg-orange-50 text-orange-700'
                      : 'border-gray-300 text-gray-700 hover:border-gray-400'
                  }`}
                >
                  <DollarSign className="w-4 h-4" />
                  Relevé bancaire
                </button>
              </div>
            </div>

            {docType === 'releve_bancaire' && (
              <>
                <div className="h-6 w-px bg-gray-300"></div>
                
                <div className="flex items-center gap-2">
                  <label className="text-sm font-medium text-gray-700">Banque:</label>
                  <select
                    value={bankName}
                    onChange={(e) => setBankName(e.target.value as BankName)}
                    className="px-3 py-1.5 border border-gray-300 rounded-lg bg-white text-gray-900 text-sm focus:outline-none focus:ring-2 focus:ring-orange-500"
                  >
                    <option value="Banque Nationale">Banque Nationale</option>
                    <option value="Banque TD">Banque TD</option>
                    <option value="Banque DESJARDINS">Banque DESJARDINS</option>
                    <option value="Banque BRC">Banque BRC</option>
                    <option value="Autre">Autre</option>
                  </select>
                </div>

                <div className="h-6 w-px bg-gray-300"></div>

                <div className="flex items-center gap-2">
                  <span className="text-sm font-medium text-gray-700">Mode IA</span>
                  <button
                    onClick={() => setAiMode(!aiMode)}
                    className={`relative inline-flex h-6 w-11 items-center rounded-full transition ${
                      aiMode ? 'bg-orange-600' : 'bg-gray-300'
                    }`}
                  >
                    <span
                      className={`inline-block h-4 w-4 transform rounded-full bg-white transition ${
                        aiMode ? 'translate-x-6' : 'translate-x-1'
                      }`}
                    />
                  </button>
                </div>
              </>
            )}
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {/* Left Panel - Upload Area */}
          <div className="bg-white rounded-xl shadow-sm p-6 border border-gray-200">
            <h2 className="text-lg font-semibold mb-4 text-gray-900">Téléverser les documents</h2>
            
            {pages.length === 0 ? (
              <div
                onDragOver={(e) => { e.preventDefault(); setIsDragging(true); }}
                onDragLeave={(e) => { e.preventDefault(); setIsDragging(false); }}
                onDrop={handleDrop}
                className={`flex flex-col items-center justify-center w-full h-96 border-2 border-dashed rounded-xl cursor-pointer transition ${
                  isDragging ? 'border-orange-500 bg-orange-50' : 'border-gray-300 hover:border-orange-500'
                }`}
                onClick={() => fileInputRef.current?.click()}
              >
                {isProcessingFiles ? (
                  <div className="flex flex-col items-center">
                    <Loader2 className="w-12 h-12 text-orange-500 animate-spin mb-3" />
                    <p className="text-sm text-gray-600">Chargement des fichiers...</p>
                  </div>
                ) : (
                  <>
                    <Upload className={`w-12 h-12 mb-3 ${isDragging ? 'text-orange-500' : 'text-gray-400'}`} />
                    <p className="mb-2 text-sm text-gray-600 font-medium">
                      Cliquez ou glissez-déposez vos documents
                    </p>
                    <p className="text-xs text-gray-500">
                      {docType === 'facture' ? 'PDF, PNG ou JPEG' : 'PDF uniquement'}
                    </p>
                  </>
                )}
                <input
                  ref={fileInputRef}
                  type="file"
                  className="hidden"
                  multiple={docType === 'facture'}
                  accept={docType === 'facture' ? '.pdf,.png,.jpg,.jpeg' : '.pdf'}
                  onChange={handleFileSelect}
                />
              </div>
            ) : (
              <div className="space-y-4">
                {pages[currentPreviewIndex] && (
                  <div className="relative bg-gray-100 rounded-xl overflow-hidden group">
                    <div className={`w-full h-[500px] flex items-center justify-center ${zoom > 100 ? 'overflow-auto' : 'overflow-x-hidden'}`}>
                      <img
                        src={pages[currentPreviewIndex].previewUrl}
                        alt={`Preview ${currentPreviewIndex + 1}`}
                        className="object-contain transition-transform duration-200"
                        style={{ 
                          transform: `scale(${zoom / 100})`,
                          transformOrigin: 'center center'
                        }}
                      />
                    </div>
                    
                    {pages.length > 1 && (
                      <>
                        <button
                          onClick={() => setCurrentPreviewIndex(Math.max(0, currentPreviewIndex - 1))}
                          disabled={currentPreviewIndex === 0}
                          className="absolute left-2 top-1/2 -translate-y-1/2 p-2 bg-white rounded-full shadow-lg hover:bg-gray-100 disabled:opacity-50 disabled:cursor-not-allowed"
                        >
                          <ChevronLeft className="w-5 h-5" />
                        </button>
                        <button
                          onClick={() => setCurrentPreviewIndex(Math.min(pages.length - 1, currentPreviewIndex + 1))}
                          disabled={currentPreviewIndex === pages.length - 1}
                          className="absolute right-2 top-1/2 -translate-y-1/2 p-2 bg-white rounded-full shadow-lg hover:bg-gray-100 disabled:opacity-50 disabled:cursor-not-allowed"
                        >
                          <ChevronRight className="w-5 h-5" />
                        </button>
                      </>
                    )}

                    <div className="absolute top-2 left-5 flex items-center gap-2 bg-white opacity-0 rounded-lg shadow-lg p-1 group-hover:opacity-100 transition-opacity duration-300">
                      <button
                        onClick={handleZoomOut}
                        disabled={zoom <= 100}
                        className="p-1.5 hover:bg-gray-100 rounded disabled:opacity-50 disabled:cursor-not-allowed transition"
                        title="Zoom arrière"
                      >
                        <Minus className="w-4 h-4" />
                      </button>
                      <span className="text-sm font-semibold text-gray-700 min-w-[45px] text-center">
                        {zoom}%
                      </span>
                      <button
                        onClick={handleZoomIn}
                        disabled={zoom >= 300}
                        className="p-1.5 hover:bg-gray-100 rounded disabled:opacity-50 disabled:cursor-not-allowed transition"
                        title="Zoom avant"
                      >
                        <Plus className="w-4 h-4" />
                      </button>
                    </div>

                    <button
                      onClick={() => deletePage(pages[currentPreviewIndex].id)}
                      className="absolute top-2 right-6 p-2 bg-red-500 hover:bg-red-600 rounded-full shadow-lg transition"
                      title="Supprimer cette page"
                    >
                      <X className="w-4 h-4 text-white" />
                    </button>

                    <div className="absolute bottom-0 left-0 right-0 bg-gradient-to-t from-black/70 to-transparent p-4">
                      <div className="text-white">
                        <p className="font-semibold text-sm">{pages[currentPreviewIndex].fileName}</p>
                        <p className="text-xs opacity-90">
                          Page {pages[currentPreviewIndex].pageNumber}/{pages[currentPreviewIndex].totalPagesInFile}
                        </p>
                      </div>
                    </div>
                  </div>
                )}

                <div className="flex justify-end">
                  <div className="bg-gray-50 px-3 py-1.5 rounded-lg border border-gray-200">
                    <p className={`text-xs font-semibold ${getPageCounterColor()}`}>
                        {totalPages} pages chargée{totalPages > 1 ? 's' : ''}
                    </p>
                  </div>
                </div>

                <div className="flex gap-3">
                  {docType === 'facture' && (
                    <button
                      onClick={() => fileInputRef.current?.click()}
                      className="flex-1 py-2.5 px-4 bg-gray-100 text-gray-700 rounded-lg font-medium hover:bg-gray-200 transition"
                    >
                      Ajouter plus
                    </button>
                  )}
                  <button
                    onClick={handleAnalyze}
                    disabled={status === 'processing' || isProcessingFiles}
                    className={`${docType === 'facture' ? 'flex-1' : 'w-full'} py-2.5 px-4 bg-orange-600 text-white rounded-lg font-semibold hover:bg-orange-700 disabled:bg-gray-400 transition`}
                  >
                    {status === 'processing' ? 'Traitement...' : 'Analyser'}
                  </button>
                </div>
                
                <input
                  ref={fileInputRef}
                  type="file"
                  className="hidden"
                  multiple={docType === 'facture'}
                  accept={docType === 'facture' ? '.pdf,.png,.jpg,.jpeg' : '.pdf'}
                  onChange={handleFileSelect}
                />
              </div>
            )}
          </div>
          {/* Right Panel - Results */}
          <div className="bg-white rounded-xl shadow-sm border border-gray-200 flex flex-col min-h-[500px] max-h-[700px] overflow-hidden">
            <h2 className="text-lg font-semibold p-6 pb-4 text-gray-900 border-b border-gray-100 flex-shrink-0">
              Données extraites
            </h2>
            
            <div className="flex-1 overflow-y-auto p-6 pt-4">
              {/* Bank Statement Flow */}
              {status === 'completed' && cacheId && docType === 'releve_bancaire' ? (
                <div className="space-y-4">
                  {/* Step 1: Download Excel */}
                  {bankStatementStep === 'download' && (
                    <>
                      <div className="flex items-center gap-2 p-3 bg-green-50 border border-green-200 rounded-xl">
                        <CheckCircle className="w-5 h-5 text-green-600" />
                        <span className="text-sm font-medium text-green-800">Étape 1: Conversion réussie</span>
                      </div>

                      <div className="flex flex-col items-center justify-center py-12">
                        <div className="w-16 h-16 bg-green-100 rounded-full flex items-center justify-center mb-4">
                          <FileText className="w-8 h-8 text-green-600" />
                        </div>
                        <p className="text-gray-900 font-medium mb-2">Fichier Excel prêt</p>
                        <p className="text-sm text-gray-600 mb-6 text-center">
                          Téléchargez le fichier pour le modifier
                        </p>
                        <button
                          onClick={handleDownloadExcel}
                          className="flex items-center gap-2 px-6 py-3 bg-green-600 text-white rounded-lg font-semibold hover:bg-green-700 transition shadow-lg hover:shadow-xl"
                        >
                          <Download className="w-5 h-5" />
                          Télécharger Excel
                        </button>
                      </div>
                    </>
                  )}

                  {/* Step 2: Edit & Upload */}
                  {bankStatementStep === 'edit' && (
                    <>
                      <div className="flex items-center gap-2 p-3 bg-blue-50 border border-blue-200 rounded-xl">
                        <CheckCircle className="w-5 h-5 text-blue-600" />
                        <span className="text-sm font-medium text-blue-800">Étape 2: Modifiez et téléversez</span>
                      </div>

                      <div className="flex flex-col items-center justify-center py-12">
                        <div className="w-16 h-16 bg-blue-100 rounded-full flex items-center justify-center mb-4">
                          <Upload className="w-8 h-8 text-blue-600" />
                        </div>
                        <p className="text-gray-900 font-medium mb-2">Modifiez le fichier Excel</p>
                        <p className="text-sm text-gray-600 mb-6 text-center px-4">
                          Ouvrez le fichier téléchargé, effectuez vos modifications si nécessaire, puis téléversez-le ici
                        </p>
                        
                        <label className="cursor-pointer">
                          <div className="flex items-center gap-2 px-6 py-3 bg-blue-600 text-white rounded-lg font-semibold hover:bg-blue-700 transition shadow-lg hover:shadow-xl">
                            <Upload className="w-5 h-5" />
                            Téléverser Excel modifié
                          </div>
                          <input
                            ref={excelInputRef}
                            type="file"
                            className="hidden"
                            accept=".xlsx,.xls"
                            onChange={handleExcelFileSelect}
                          />
                        </label>
                      </div>
                    </>
                  )}

                  {/* Step 3: Confirm & Send */}
                  {bankStatementStep === 'confirm' && editedExcelFile && (
                    <>
                      <div className="flex items-center gap-2 p-3 bg-purple-50 border border-purple-200 rounded-xl">
                        <CheckCircle className="w-5 h-5 text-purple-600" />
                        <span className="text-sm font-medium text-purple-800">Étape 3: Confirmez et envoyez</span>
                      </div>

                      <div className="space-y-4">
                        <div className="p-4 bg-gray-50 rounded-lg space-y-3">
                          <div className="flex items-center justify-between">
                            <span className="text-sm font-medium text-gray-700">Banque:</span>
                            <span className="text-sm text-gray-900 font-semibold">{bankName}</span>
                          </div>
                          <div className="flex items-center justify-between">
                            <span className="text-sm font-medium text-gray-700">Fichier original:</span>
                            <span className="text-sm text-gray-900 truncate max-w-[200px]">{pages[0]?.file?.name}</span>
                          </div>
                          <div className="flex items-center justify-between">
                            <span className="text-sm font-medium text-gray-700">Fichier modifié:</span>
                            <span className="text-sm text-gray-900 truncate max-w-[200px]">{editedExcelFile.name}</span>
                          </div>
                        </div>

                        <button
                          onClick={handleSaveBankStatement}
                          disabled={isSaving}
                          className="w-full flex items-center justify-center gap-2 py-3.5 px-4 bg-purple-600 text-white rounded-xl font-semibold hover:bg-purple-700 disabled:bg-gray-400 disabled:cursor-not-allowed transition shadow-lg hover:shadow-xl"
                        >
                          {isSaving ? (
                            <>
                              <Loader2 className="w-5 h-5 animate-spin" />
                              Enregistrement en cours...
                            </>
                          ) : (
                            <>
                              <Save className="w-5 h-5" />
                              Confirmer et envoyer
                            </>
                          )}
                        </button>
                      </div>
                    </>
                  )}

                  {/* Step 4: Saved */}
                  {bankStatementStep === 'saved' && (
                    <div className="flex flex-col items-center justify-center py-12">
                      <div className="relative mb-6 flex items-center justify-center">
                        <div className="absolute inset-0 w-21 h-21 bg-green-200 rounded-full animate-[ping_1.2s_ease-out]" />
                        <div className="relative w-20 h-20 bg-green-100 rounded-full flex items-center justify-center animate-[scale-in_0.6s_ease-out]">
                          <CheckCircle
                            className="w-10 h-10 text-green-600 animate-[check-in_0.8s_ease-out_0.3s_both]"
                            style={{
                              transform: 'translate(-1px, 1px)', 
                              transformOrigin: 'center center',
                            }}
                          />
                        </div>
                      </div>
                      <p className="text-gray-900 font-semibold text-lg mb-2 animate-[fade-in_0.5s_ease-out_0.4s_both]">
                        Relevé bancaire enregistré
                      </p>
                      <p className="text-sm text-gray-600 animate-[fade-in_0.5s_ease-out_0.5s_both]">
                        Les données ont été sauvegardées avec succès
                      </p>
                    </div>
                  )}
                </div>
              ) : status === 'completed' && extractedInvoices.length > 0 ? (
                /* Invoice Flow */
                <div className="space-y-4">
                  <div className="flex items-center justify-between p-3 bg-green-50 border border-green-200 rounded-xl">
                    <div className="flex items-center gap-2">
                      <CheckCircle className="w-5 h-5 text-green-600" />
                      <span className="text-sm font-medium text-green-800">Extraction réussie</span>
                    </div>
                    <span className="text-xs font-semibold text-green-700 bg-green-100 px-2 py-1 rounded-full">
                      {extractedInvoices.length} facture{extractedInvoices.length > 1 ? 's' : ''}
                    </span>
                  </div>

                  {saveSuccess && (
                    <div className="flex items-center gap-2 p-3 bg-blue-50 border border-blue-200 rounded-xl animate-[fade-in_0.3s_ease-out]">
                      <CheckCircle className="w-5 h-5 text-blue-600" />
                      <span className="text-sm font-medium text-blue-800">Les données ont été sauvegardées avec succès</span>
                    </div>
                  )}
                  
                  {editedInvoices[currentPreviewIndex] && (
                    <div className="space-y-3">
                      <div className="border border-gray-200 rounded-xl overflow-hidden">
                        <div className="w-full flex items-center justify-between p-4 bg-gray-50">
                          <div className="flex items-center gap-3">
                            <FileText className="w-5 h-5 text-orange-600" />
                            <div className="text-left">
                              <p className="text-sm font-semibold text-gray-900">
                                Facture #{currentPreviewIndex + 1} de {editedInvoices.length}
                              </p>
                              <p className="text-xs text-gray-600">
                                {editedInvoices[currentPreviewIndex].fournisseur?.value || 'Fournisseur inconnu'} - {editedInvoices[currentPreviewIndex].date_facture?.value || 'N/A'}
                              </p>
                            </div>
                          </div>
                        </div>

                        <div className="p-4 space-y-3 bg-white">
                          {Object.entries(editedInvoices[currentPreviewIndex]).map(([key, field]) => (
                            <div key={key} className="space-y-1">
                              <div className="flex items-center justify-between">
                                <label className="text-xs font-medium text-gray-700 uppercase tracking-wide">
                                  {key.replace(/_/g, ' ')}
                                </label>
                                {field?.confidence !== undefined && (
                                  <span className={`text-xs px-2 py-0.5 rounded-full border ${getConfidenceColor(field.confidence)}`}>
                                    {Math.round(field.confidence * 100)}%
                                  </span>
                                )}
                              </div>
                              <input
                                type="text"
                                value={field?.value || ''}
                                onChange={(e) => handleFieldEdit(currentPreviewIndex, key, e.target.value)}
                                className="w-full px-3 py-2 border border-gray-300 rounded-lg bg-white text-gray-900 text-sm focus:outline-none focus:ring-2 focus:ring-orange-500 focus:border-transparent transition"
                                placeholder={`Entrer ${key.replace(/_/g, ' ')}`}
                              />
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              ) : status === 'processing' ? (
                <div className="flex flex-col items-center justify-center py-12">
                  <div className="relative w-24 h-24 mb-4">
                    <div className="absolute inset-0 rounded-full border-4 border-gray-200"></div>
                    <div 
                      className="absolute inset-0 rounded-full border-4 border-transparent border-t-orange-600 animate-spin"
                      style={{ animationDuration: '1s' }}
                    ></div>
                    
                    <div className="absolute inset-2 rounded-full bg-orange-50 flex items-center justify-center">
                      <span className="text-xl font-bold text-orange-600">
                        {Progress}%
                      </span>
                    </div>
                  </div>
                  <p className="text-gray-900 font-medium mb-1">
                      Traitement en cours...
                  </p>
                  <p className="text-sm text-gray-500">Veuillez patienter</p>
                </div>
              ) : (
                <div className="flex flex-col items-center justify-center py-12 text-center">
                  <div className="w-16 h-16 bg-gray-100 rounded-full flex items-center justify-center mb-4">
                    <FileText className="w-8 h-8 text-gray-400" />
                  </div>
                  <p className="text-gray-600 font-medium">Aucune donnée</p>
                  <p className="text-sm text-gray-500">Téléversez et analysez des documents</p>
                </div>
              )}
            </div>

            {/* Fixed Button Section */}
            {status === 'completed' && extractedInvoices.length > 0 && docType === 'facture' && (
              <div className="p-6 pt-4 border-t border-gray-200 flex-shrink-0 bg-white">
                <button
                  onClick={handleSaveInvoices}
                  disabled={isSaving || saveSuccess}
                  className="w-full flex items-center justify-center gap-2 py-3.5 px-4 bg-blue-600 text-white rounded-xl font-semibold hover:bg-blue-700 disabled:bg-gray-400 disabled:cursor-not-allowed transition shadow-lg hover:shadow-xl"
                >
                  {isSaving ? (
                    <>
                      <Loader2 className="w-5 h-5 animate-spin" />
                      Enregistrement en cours...
                    </>
                  ) : saveSuccess ? (
                    <>
                      <CheckCircle className="w-5 h-5" />
                      Enregistré
                    </>
                  ) : (
                    <>
                      <Save className="w-5 h-5" />
                      Confirmer et envoyer
                    </>
                  )}
                </button>
              </div>
            )}
          </div>

      {/* Error Toast */}
      {error && (
        <div className="fixed top-20 left-1/2 transform -translate-x-1/2 z-50 w-full max-w-md px-4 animate-[fade-in_0.3s]">
          <div className="flex items-start gap-3 p-4 bg-red-50 border border-red-200 rounded-xl shadow-lg">
            <AlertCircle className="w-5 h-5 text-red-600 flex-shrink-0" />
            <div className="flex-1">
              <p className="text-sm font-medium text-red-800">Erreur</p>
              <p className="text-sm text-red-700">{error}</p>
            </div>
            <button onClick={() => setError(null)} className="p-1 hover:bg-red-100 rounded-lg">
              <X className="w-4 h-4 text-red-600" />
            </button>
          </div>
        </div>
      )}
        </div>
      </div>
    </div>
  );
}