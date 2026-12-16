(function () {
  const WEEKDAY_CODES = ["SU", "MO", "TU", "WE", "TH", "FR", "SA"];

  function pad(n) {
    return String(n).padStart(2, "0");
  }

  function toDateInputValue(d) {
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
  }

  function toTimeInputValue(d) {
    return pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function weekdayCode(d) {
    return WEEKDAY_CODES[d.getDay()];
  }

  function toDateInputValueUTC(d) {
    return d.getUTCFullYear() + "-" + pad(d.getUTCMonth() + 1) + "-" + pad(d.getUTCDate());
  }

  function resolveDateValue(start, allDay, dateStr) {
    if (dateStr && dateStr.length >= 10) {
      return dateStr.slice(0, 10);
    }
    if (allDay && start instanceof Date) {
      return toDateInputValueUTC(start);
    }
    return toDateInputValue(start instanceof Date ? start : new Date());
  }

  function dateFromParts(dateValue) {
    const parts = dateValue.split("-");
    if (parts.length !== 3) return new Date();
    return new Date(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  }

  function formatDayLabel(d) {
    return d.toLocaleDateString(undefined, {
      weekday: "long",
      month: "long",
      day: "numeric",
      year: "numeric",
    });
  }

  function resetCreateForms() {
    const title = document.getElementById("event_title");
    if (title) title.value = "";
    const location = document.getElementById("event_location");
    if (location) location.value = "";
    const purpose = document.getElementById("interview_purpose");
    if (purpose) purpose.value = "Interview";
    const who = document.getElementById("cal_who_text");
    if (who) who.value = "";
    const member = document.getElementById("cal_member_id");
    if (member) member.value = "";
    resetRecurrenceForms();
    const category = document.getElementById("event_category");
    if (category) category.value = "";
    document.querySelectorAll("#calEventForm textarea, #calInterviewForm textarea, #calTalkForm textarea").forEach(function (el) {
      el.value = "";
    });
    const talkForm = document.getElementById("calTalkForm");
    if (talkForm) {
      talkForm.querySelectorAll(".cal-speaker-text, .cal-speaker-topic, .cal-speaker-calling").forEach(function (el) {
        el.value = "";
      });
      const assigned = talkForm.querySelector("#cal_talk_kind_assigned");
      if (assigned) assigned.checked = true;
      resetSpeakerSlots(talkForm);
    }
    if (window.MemberSelectFilter) {
      window.MemberSelectFilter.resetWithin(document.getElementById("calCreateModal"));
    }
    if (window.CallingSelectFilter) {
      window.CallingSelectFilter.resetWithin(document.getElementById("calCreateModal"));
    }
    const suggestedTalkId = document.getElementById("cal_suggested_talk_id");
    if (suggestedTalkId) suggestedTalkId.value = "";
    const calSuggestedForm = document.getElementById("cal-suggested-talk-add-form");
    if (calSuggestedForm) {
      resetSuggestedSlots(calSuggestedForm);
      calSuggestedForm.querySelectorAll(".cal-suggested-speaker-text, .cal-suggested-topic-input, .cal-suggested-calling").forEach(function (el) {
        el.value = "";
      });
      const calSuggestedNotes = document.getElementById("cal_suggested_notes");
      if (calSuggestedNotes) calSuggestedNotes.value = "";
      showCalSuggestedError("");
    }
  }

  function resetSuggestedSlots(form) {
    if (!form) return;
    form.querySelectorAll(".cal-suggested-slot").forEach(function (slot, index) {
      slot.classList.toggle("d-none", index > 0);
    });
    const addBtn = form.querySelector(".cal-add-suggested-slot");
    if (addBtn) addBtn.classList.remove("d-none");
  }

  function showCalSuggestedError(message) {
    const el = document.querySelector(".cal-suggested-modal-error");
    if (!el) return;
    if (!message) {
      el.classList.add("d-none");
      el.textContent = "";
      return;
    }
    el.textContent = message;
    el.classList.remove("d-none");
  }

  function activateCreateTab(tabId) {
    const tabBtn = document.getElementById(tabId);
    if (!tabBtn) return;
    if (window.bootstrap && bootstrap.Tab) {
      try {
        bootstrap.Tab.getOrCreateInstance(tabBtn).show();
        return;
      } catch (e) {
        /* fall through to native click */
      }
    }
    tabBtn.click();
  }

  function resetSpeakerSlots(form) {
    if (!form) return;
    const slots = form.querySelectorAll(".cal-speaker-slot");
    slots.forEach(function (slot, index) {
      slot.classList.toggle("d-none", index > 0);
    });
    const addBtn = form.querySelector("#calAddSpeakerSlot");
    if (addBtn) addBtn.classList.remove("d-none");
  }

  function visibleSpeakerSlots(form) {
    return Array.from(form.querySelectorAll(".cal-speaker-slot")).filter(function (slot) {
      return !slot.classList.contains("d-none");
    });
  }

  function bindSpeakerSlotControls(form) {
    if (!form || form.dataset.speakerSlotsBound) return;
    form.dataset.speakerSlotsBound = "1";

    const addBtn = form.querySelector("#calAddSpeakerSlot");
    if (addBtn) {
      addBtn.addEventListener("click", function () {
        const hidden = form.querySelector(".cal-speaker-slot.d-none");
        if (!hidden) {
          addBtn.classList.add("d-none");
          return;
        }
        hidden.classList.remove("d-none");
        if (window.MemberSelectFilter) {
          window.MemberSelectFilter.bindWithin(hidden);
        }
        if (window.CallingSelectFilter) {
          window.CallingSelectFilter.bindWithin(hidden);
        }
        const nextHidden = form.querySelector(".cal-speaker-slot.d-none");
        if (!nextHidden) addBtn.classList.add("d-none");
      });
    }

    form.querySelectorAll(".cal-remove-speaker-slot").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const slot = btn.closest(".cal-speaker-slot");
        if (!slot) return;
        slot.querySelectorAll(".member-filter-input").forEach(function (input) {
          if (typeof input._memberFilterReset === "function") {
            input._memberFilterReset();
          } else {
            input.value = "";
          }
        });
        slot.querySelectorAll(".cal-speaker-text, .cal-speaker-topic, .cal-speaker-calling").forEach(function (el) {
          el.value = "";
        });
        const slots = Array.from(form.querySelectorAll(".cal-speaker-slot"));
        const index = slots.indexOf(slot);
        if (index <= 0) return;
        slot.classList.add("d-none");
        if (addBtn) addBtn.classList.remove("d-none");
      });
    });
  }

  function callingValueForSlot(slot, slotNum) {
    const byClass = slot.querySelector(".cal-speaker-calling, [data-calling-filter]");
    if (byClass && (byClass.value || "").trim()) return byClass.value.trim();
    const byId = document.getElementById("cal_talk_calling_" + slotNum);
    if (byId && (byId.value || "").trim()) return byId.value.trim();
    return byClass ? (byClass.value || "").trim() : byId ? (byId.value || "").trim() : "";
  }

  function collectCalendarSpeakers(form) {
    const speakers = [];
    visibleSpeakerSlots(form).forEach(function (slot) {
      const slotNum = Number(slot.getAttribute("data-slot") || "0");
      const memberSelect = slot.querySelector('select[id^="cal_talk_member_id_"]');
      const speakerText = slot.querySelector(".cal-speaker-text");
      const topic = slot.querySelector(".cal-speaker-topic");
      const memberId = memberSelect ? memberSelect.value : "";
      const text = speakerText ? speakerText.value.trim() : "";
      const calling = callingValueForSlot(slot, slotNum);
      const topicText = topic ? topic.value.trim() : "";
      if (!memberId && !text) return;
      speakers.push({
        member_id: memberId || null,
        speaker_text: text || null,
        calling: calling || null,
        topic: topicText,
        sort_order: slotNum,
      });
    });
    return speakers;
  }

  function suggestionSortOrder(suggestion) {
    const raw = suggestion && (suggestion.sort_order != null ? suggestion.sort_order : suggestion.sortOrder);
    const n = Number(raw);
    if (n >= 1 && n <= 4) return n;
    return 1;
  }

  function showSpeakerSlotsThrough(form, slotNum) {
    if (!form) return;
    form.querySelectorAll(".cal-speaker-slot").forEach(function (slot) {
      const n = Number(slot.getAttribute("data-slot") || "0");
      slot.classList.toggle("d-none", n < 1 || n > slotNum);
      if (n <= slotNum && n > 1 && window.MemberSelectFilter) {
        window.MemberSelectFilter.bindWithin(slot);
      }
      if (n <= slotNum && n > 1 && window.CallingSelectFilter) {
        window.CallingSelectFilter.bindWithin(slot);
      }
    });
    const addBtn = form.querySelector("#calAddSpeakerSlot");
    if (addBtn) {
      addBtn.classList.toggle("d-none", !form.querySelector(".cal-speaker-slot.d-none"));
    }
  }

  function fillTalkFromSuggestion(suggestion) {
    const form = document.getElementById("calTalkForm");
    if (!form || !suggestion) return;

    const idField = document.getElementById("cal_suggested_talk_id");
    if (idField) idField.value = suggestion.id ? String(suggestion.id) : "";

    resetSpeakerSlots(form);
    const order = suggestionSortOrder(suggestion);
    showSpeakerSlotsThrough(form, order);
    const slot = form.querySelector('.cal-speaker-slot[data-slot="' + order + '"]');
    if (!slot) return;

    const member = slot.querySelector('select[id^="cal_talk_member_id_"]');
    const filterInput = slot.querySelector(".member-filter-input");
    if (member) {
      member.value = suggestion.member_id ? String(suggestion.member_id) : "";
      if (filterInput && suggestion.member_id) {
        const selected = member.options[member.selectedIndex];
        filterInput.value = selected ? selected.getAttribute("data-member-name") || selected.textContent.split("·")[0].trim() : "";
      }
      member.dispatchEvent(new Event("change", { bubbles: true }));
    }

    const speakerText = slot.querySelector(".cal-speaker-text");
    if (speakerText) speakerText.value = suggestion.speaker_text || "";

    const callingInput = slot.querySelector(".cal-speaker-calling");
    if (callingInput && suggestion.calling) callingInput.value = suggestion.calling;

    const topic = slot.querySelector(".cal-speaker-topic");
    if (topic) topic.value = suggestion.topic || "";

    const notes = document.getElementById("cal_talk_notes");
    if (notes) notes.value = suggestion.notes || "";

    const assigned = form.querySelector("#cal_talk_kind_assigned");
    if (assigned) assigned.checked = true;
  }

  function dispatchTalkDateChange() {
    const talkForm = document.getElementById("calTalkForm");
    if (!talkForm) return;
    const dateInput = talkForm.querySelector('[name="talk_date"]');
    if (dateInput) {
      dateInput.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }

  function setAllDayState(formRoot, allDay) {
    if (!formRoot) return;
    const timeRow = formRoot.querySelector(":scope > .cal-time-row, .cal-time-row");
    const startInputs = formRoot.querySelectorAll(".cal-start-time");
    const endInputs = formRoot.querySelectorAll(".cal-end-time");
    if (timeRow) {
      timeRow.classList.toggle("d-none", allDay);
    }
    startInputs.forEach(function (el) {
      el.disabled = allDay;
      el.required = !allDay;
    });
    endInputs.forEach(function (el) {
      el.disabled = allDay;
      el.required = !allDay;
    });
  }

  function syncDates(dateValue) {
    document.querySelectorAll(".cal-event-date, .cal-talk-date, .cal-suggested-date").forEach(function (el) {
      el.value = dateValue;
    });
  }

  function setEventEndDate(dateValue) {
    document.querySelectorAll(".cal-event-end-date").forEach(function (el) {
      el.value = dateValue || "";
      const form = el.closest("form");
      const startEl = form ? form.querySelector('[name="event_date"]') : null;
      if (startEl && startEl.value) el.min = startEl.value;
    });
  }

  function validateEventDateRange(form) {
    const startEl = form.querySelector('[name="event_date"]');
    const endEl = form.querySelector('[name="event_end_date"]');
    if (!startEl || !endEl || !endEl.value || !startEl.value) return "";
    if (endEl.value < startEl.value) {
      return "End date must be on or after the start date.";
    }
    return "";
  }

  function bindEventEndDate(modalEl) {
    const form = modalEl.querySelector("#calEventForm");
    if (!form || form.dataset.endDateBound) return;
    form.dataset.endDateBound = "1";
    const startEl = form.querySelector('[name="event_date"]');
    const endEl = form.querySelector('[name="event_end_date"]');
    if (!startEl || !endEl) return;
    startEl.addEventListener("change", function () {
      if (startEl.value) endEl.min = startEl.value;
      if (!endEl.value || endEl.value < startEl.value) {
        endEl.value = startEl.value;
      }
    });
  }

  function syncTimes(startValue, endValue) {
    document.querySelectorAll(".cal-start-time").forEach(function (el) {
      el.value = startValue;
    });
    document.querySelectorAll(".cal-end-time").forEach(function (el) {
      el.value = endValue;
    });
  }

  function isWeeklyFreq(value) {
    return value === "weekly" || value === "biweekly" || value === "every_3_weeks" || value === "every_4_weeks";
  }

  function nthWeekdayFromDate(d) {
    const n = Math.floor((d.getDate() - 1) / 7) + 1;
    return { n: n >= 5 ? -1 : n, code: weekdayCode(d) };
  }

  function syncRecurrenceForm(form) {
    if (!form) return;
    const freq = form.querySelector(".cal-recurrence-freq");
    const wrap = form.querySelector(".cal-weekdays-wrap");
    const nthWrap = form.querySelector(".cal-monthly-nth-wrap");
    if (!freq) return;
    if (wrap) wrap.classList.toggle("d-none", !isWeeklyFreq(freq.value));
    if (nthWrap) nthWrap.classList.toggle("d-none", freq.value !== "monthly_nth");
  }

  function resetRecurrenceForms(forDate) {
    document.querySelectorAll("#calCreateModal [name='recurrence_until']").forEach(function (el) {
      el.value = "";
    });
    document.querySelectorAll("#calCreateModal .cal-recurrence-freq").forEach(function (freq) {
      freq.value = "none";
      syncRecurrenceForm(freq.closest("form"));
    });
    document.querySelectorAll('#calCreateModal input[name="recurrence_byweekday"]').forEach(function (el) {
      el.checked = false;
    });
    const day = forDate instanceof Date ? forDate : new Date();
    const nth = nthWeekdayFromDate(day);
    document.querySelectorAll(
      '#calCreateModal input[name="recurrence_byweekday"][value="' + nth.code + '"]'
    ).forEach(function (dayBox) {
      dayBox.checked = true;
    });
    document.querySelectorAll("#calCreateModal .cal-recurrence-bysetpos").forEach(function (el) {
      el.value = String(nth.n);
    });
    document.querySelectorAll("#calCreateModal .cal-recurrence-nth-weekday").forEach(function (el) {
      el.value = nth.code;
    });
  }

  function bindRecurrenceControls(modalEl) {
    modalEl.querySelectorAll(".cal-recurrence-freq").forEach(function (freq) {
      if (freq.dataset.bound) return;
      freq.dataset.bound = "1";
      freq.addEventListener("change", function () {
        syncRecurrenceForm(freq.closest("form"));
      });
    });
  }

  function bindAllDayControls(modalEl) {
    const checkbox = modalEl.querySelector("#all_day_event");
    const eventPane = modalEl.querySelector("#cal-pane-event");
    if (!checkbox || !eventPane || checkbox.dataset.bound) return;
    checkbox.dataset.bound = "1";
    checkbox.addEventListener("change", function () {
      setAllDayState(eventPane, checkbox.checked);
    });
  }

  function showFormError(selector, message) {
    const el = document.querySelector(selector);
    if (!el) return;
    if (!message) {
      el.classList.add("d-none");
      el.textContent = "";
      return;
    }
    el.textContent = message;
    el.classList.remove("d-none");
  }

  function showCalTalkError(message) {
    showFormError(".cal-talk-form-error", message);
  }

  function clearCalendarFormErrors() {
    showFormError(".cal-talk-form-error", "");
    showFormError(".cal-event-form-error", "");
    showFormError(".cal-interview-form-error", "");
    showCalSuggestedError("");
  }

  function afterCalendarSaveSuccess() {
    if (window.CalCreateForm && window.CalCreateForm.modal) {
      window.CalCreateForm.modal.hide();
    }
    if (window.refreshBranchCalendar) {
      window.refreshBranchCalendar();
    } else if (window.branchCalendar && window.branchCalendar.refetchEvents) {
      window.branchCalendar.refetchEvents();
    }
    if (window.SuggestedTalks && window.SuggestedTalks.refresh) {
      window.SuggestedTalks.refresh();
    }
    resetCreateForms();
  }

  function bindCalendarTalkForm(form) {
    if (!form || form.dataset.ajaxBound) return;
    form.dataset.ajaxBound = "1";
    bindSpeakerSlotControls(form);

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      showFormError(".cal-talk-form-error", "");
      const submitBtn = form.querySelector('[type="submit"]');
      if (submitBtn) submitBtn.disabled = true;

      const talkKindInput = form.querySelector('input[name="talk_kind"]:checked');
      const talkKind = talkKindInput ? talkKindInput.value : "assigned";
      const talkDate = form.querySelector('[name="talk_date"]')?.value || "";
      const notes = form.querySelector('[name="notes"]')?.value || "";
      const suggestedTalkId = document.getElementById("cal_suggested_talk_id")?.value || "";
      const speakers = collectCalendarSpeakers(form);

      try {
        const res = await fetch("/api/calendar/talks", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            talk_date: talkDate,
            talk_kind: talkKind,
            notes: notes,
            suggested_talk_id: suggestedTalkId || null,
            speakers: speakers,
          }),
        });
        const data = await res.json().catch(function () {
          return {};
        });
        if (!res.ok || !data.ok) {
          showFormError(".cal-talk-form-error", data.error || "Could not save.");
          return;
        }
        afterCalendarSaveSuccess();
      } catch (e) {
        showFormError(".cal-talk-form-error", "Could not save.");
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  }

  function bindCalendarAjaxForm(form, errorSelector) {
    if (!form || form.dataset.ajaxBound) return;
    if (!form.querySelector('[name="respond_json"]')) return;
    form.dataset.ajaxBound = "1";
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      showFormError(errorSelector, "");
      if (form.id === "calEventForm") {
        const dateError = validateEventDateRange(form);
        if (dateError) {
          showFormError(errorSelector, dateError);
          return;
        }
      }
      const submitBtn = form.querySelector('[type="submit"]');
      if (submitBtn) submitBtn.disabled = true;
      try {
        const res = await fetch(form.action, {
          method: "POST",
          body: new FormData(form),
        });
        const data = await res.json().catch(function () {
          return {};
        });
        if (!res.ok || !data.ok) {
          showFormError(errorSelector, data.error || "Could not save.");
          return;
        }
        afterCalendarSaveSuccess();
      } catch (e) {
        showFormError(errorSelector, "Could not save.");
      } finally {
        if (submitBtn) submitBtn.disabled = false;
      }
    });
  }

  function bindCalendarAjaxForms() {
    bindCalendarTalkForm(document.getElementById("calTalkForm"));
    bindCalendarAjaxForm(document.getElementById("calEventForm"), ".cal-event-form-error");
    bindCalendarAjaxForm(document.getElementById("calInterviewForm"), ".cal-interview-form-error");
  }

  const CalCreateForm = {
    modal: null,
    modalTitleEl: null,

    init: function (modalEl) {
      this.modal = modalEl ? new bootstrap.Modal(modalEl) : null;
      this.modalTitleEl = modalEl ? modalEl.querySelector("#calCreateModalLabel") : null;
      if (!modalEl) return;
      bindRecurrenceControls(modalEl);
      bindAllDayControls(modalEl);
      bindEventEndDate(modalEl);
      bindCalendarAjaxForms();
      setAllDayState(modalEl.querySelector("#cal-pane-event"), false);
      setAllDayState(modalEl.querySelector("#cal-pane-interview"), false);
      if (!modalEl.dataset.memberFilterRecaptureBound) {
        modalEl.dataset.memberFilterRecaptureBound = "1";
        modalEl.addEventListener("shown.bs.modal", function () {
          if (window.MemberSelectFilter && window.MemberSelectFilter.recaptureWithin) {
            window.MemberSelectFilter.recaptureWithin(modalEl);
          }
        });
        modalEl.querySelectorAll('[data-bs-toggle="tab"]').forEach(function (tabBtn) {
          tabBtn.addEventListener("shown.bs.tab", function () {
            if (window.MemberSelectFilter && window.MemberSelectFilter.recaptureWithin) {
              window.MemberSelectFilter.recaptureWithin(modalEl);
            }
          });
        });
      }
    },

    openFromCalendar: function (start, end, allDay, dateStr, extra) {
      this.open(
        Object.assign(
          {
            start: start,
            end: end,
            allDay: allDay,
            dateStr: dateStr,
          },
          extra || {}
        )
      );
    },

    openForSuggestion: function (suggestion, dateStr) {
      const start = dateStr ? dateFromParts(dateStr) : new Date();
      this.open({
        start: start,
        end: start,
        allDay: true,
        dateStr: dateStr || "",
        tab: "cal-tab-talk",
        suggestion: suggestion,
      });
    },

    open: function (opts) {
      if (!this.modal) return;
      const allDay = !!opts.allDay;
      let start = opts.start instanceof Date ? new Date(opts.start) : new Date();
      let end = opts.end instanceof Date ? new Date(opts.end) : new Date(start.getTime() + 60 * 60 * 1000);

      resetCreateForms();
      clearCalendarFormErrors();

      const dateValue = resolveDateValue(start, allDay, opts.dateStr);
      syncDates(dateValue);
      setEventEndDate(dateValue);

      const titleDate = dateFromParts(dateValue);

      if (allDay) {
        syncTimes("09:00", "10:00");
      } else {
        if (end <= start) {
          end = new Date(start.getTime() + 60 * 60 * 1000);
        }
        syncTimes(toTimeInputValue(start), toTimeInputValue(end));
      }

      const allDayBox = document.getElementById("all_day_event");
      const eventPane = document.getElementById("cal-pane-event");
      if (allDayBox && eventPane) {
        allDayBox.checked = allDay;
        setAllDayState(eventPane, allDay);
      }

      if (this.modalTitleEl) {
        this.modalTitleEl.textContent = "Add to calendar — " + formatDayLabel(titleDate);
      }

      resetRecurrenceForms(titleDate);

      if (opts.tab) {
        activateCreateTab(opts.tab);
      } else {
        activateCreateTab("cal-tab-event");
      }

      dispatchTalkDateChange();
      if (opts.suggestion) {
        fillTalkFromSuggestion(opts.suggestion);
      }
      this.modal.show();
    },
  };

  window.CalCreateForm = CalCreateForm;
  window.showCalSuggestedError = showCalSuggestedError;
})();
