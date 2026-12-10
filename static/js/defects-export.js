function defectsPdfDocument(report) {
    const body = [report.headers.map(text => ({text, style: 'heading'})), ...report.rows];
    return {
        pageSize: 'A4',
        pageOrientation: 'landscape',
        pageMargins: [25, 28, 25, 32],
        defaultStyle: {fontSize: 8},
        styles: {
            heading: {bold: true, fillColor: '#e9ecef'}
        },
        content: [
            {text: report.name, fontSize: 17, bold: true, margin: [0, 0, 0, 4]},
            {text: report.period, margin: [0, 0, 0, 12]},
            report.rows.length ? {
                layout: 'lightHorizontalLines',
                table: {
                    headerRows: 1,
                    widths: report.name === 'Formy'
                        ? [43, 42, '*', '*', 36, 44, 63, 88, 59, '*', '*']
                        : [36, 40, 58, '*', '*', 62, '*', 68, 51, 52, 88],
                    body
                }
            } : {text: 'Brak danych'}
        ],
        footer: (page, total) => ({text: page + ' / ' + total, alignment: 'right', margin: [25, 0]})
    };
}

function defectsCsv(report) {
    return '\ufeff' + [report.headers, ...report.rows].map(row => row.map(value => {
        const safe = /^\s*[=+@-]/.test(value) ? "'" + value : value;
        return '"' + safe.replace(/"/g, '""') + '"';
    }).join(';')).join('\r\n') + '\r\n';
}

const dateFilter = document.getElementById('defects-date-filter');
if (dateFilter) {
    const start = dateFilter.elements.date_from;
    const end = dateFilter.elements.date_to;
    const activeTab = dateFilter.elements.tab;
    const validate = () => {
        end.setCustomValidity(start.value && end.value && start.value > end.value
            ? 'Data końcowa nie może być wcześniejsza niż początkowa.' : '');
    };
    start.addEventListener('input', validate);
    end.addEventListener('input', validate);
    dateFilter.addEventListener('submit', event => {
        validate();
        if (!dateFilter.reportValidity()) event.preventDefault();
    });

    $(function () {
        const tabs = $('#mainTab a[data-toggle="tab"]');
        tabs.on('shown.bs.tab', function () {
            activeTab.value = this.hash.slice(1);
        });
        if (activeTab.value === 'formy') $('#formy-tab').tab('show');
    });

    document.querySelectorAll('.defects-export').forEach(actions => {
        actions.addEventListener('click', event => {
            const button = event.target.closest('button');
            if (!button) return;
            const status = actions.querySelector('[role="status"]');
            status.textContent = '';
            try {
                const table = $(actions.closest('.tab-pane').querySelector('table')).DataTable();
                const headers = Array.from(table.table().header().rows[0].cells, cell => cell.textContent.trim());
                const rows = table.rows({search: 'applied', order: 'applied', page: 'all'}).nodes().toArray()
                    .map(row => Array.from(row.cells, cell => cell.textContent.trim()));
                const from = dateFilter.dataset.appliedFrom;
                const to = dateFilter.dataset.appliedTo;
                const report = {name: actions.dataset.name, period: from + ' - ' + to, headers, rows};
                const filename = actions.dataset.report + '_' + from + '_' + to;
                if (button.value === 'pdf') {
                    pdfMake.createPdf(defectsPdfDocument(report)).download(filename + '.pdf');
                    return;
                }
                const url = URL.createObjectURL(new Blob([defectsCsv(report)], {type: 'text/csv;charset=utf-8'}));
                const link = document.createElement('a');
                link.href = url;
                link.download = filename + '.csv';
                document.body.append(link);
                link.click();
                link.remove();
                setTimeout(() => URL.revokeObjectURL(url), 1000);
            } catch (error) {
                status.textContent = 'Nie udało się pobrać raportu. Spróbuj ponownie.';
            }
        });
    });
}
