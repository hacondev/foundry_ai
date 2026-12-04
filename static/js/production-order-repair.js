$(function () {
    var repairModal = $('#production-order-repair');
    repairModal.find('form').on('submit', function (event) {
        if (this.dataset.submitted) {
            event.preventDefault();
            return;
        }
        this.dataset.submitted = 'true';
        $(this).find('#production-order-repair-save').prop('disabled', true);
    });
    var activeRepairs = $('#production-order-active-repairs');
    $('#table_production_orders').on('click keydown', 'tbody tr[data-repair-serial]', function (event) {
        if ($(event.target).closest('a, button, input, select, textarea, label, .modal').length) return;
        if (event.type === 'keydown' && (event.target !== this || !['Enter', ' '].includes(event.key))) return;
        event.preventDefault();
        $('#production-order-repair-serial').text(this.dataset.repairSerial);
        $('#production-order-repair-form-id').text(this.dataset.repairFormId || '—');
        $('#production-order-repair-serial-id').val(this.dataset.repairSerialId);
        $('#production-order-end-repair-serial-id').val(this.dataset.repairSerialId);
        var repairs = JSON.parse(this.dataset.activeRepairs || '[]') || [];
        var hasActiveRepairs = repairs.length > 0;
        $('#production-order-repair-fields').prop('hidden', hasActiveRepairs)
            .find('select').val('').prop('disabled', hasActiveRepairs);
        $('#production-order-repair-save').prop({ hidden: hasActiveRepairs, disabled: hasActiveRepairs });
        $('#production-order-repair-empty').prop('hidden', hasActiveRepairs);
        activeRepairs.empty().prop('hidden', !hasActiveRepairs);
        repairs.forEach(function (repair) {
            var label = $('<div>').text(repair.naprawa || 'Naprawa');
            if (repair.miejsce_naprawy) {
                $('<small class="d-block text-muted">').text('Miejsce naprawy: ' + repair.miejsce_naprawy)
                    .appendTo(label);
            }
            var button = $('<button>', {
                type: 'submit',
                form: 'production-order-end-repair',
                name: 'end_repair_id',
                value: repair.id,
                class: 'btn btn-outline-danger btn-sm ml-2',
                text: 'Zakończ naprawę'
            });
            $('<li class="list-group-item d-flex justify-content-between align-items-center">')
                .append(label, button).appendTo(activeRepairs);
        });
        var row = this;
        repairModal.one('hidden.bs.modal', function () { row.focus(); });
        repairModal.modal('show');
    });
});
